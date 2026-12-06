"""Distributed exclusive claims using an injected etcd3 client.
Lease expiry permits retry; consumers must fence external side effects.
"""
import re
import secrets
class Claims:
    def __init__(self,client,prefix="/gryvia/claims"):
        if not re.fullmatch(r"/[a-zA-Z0-9/_-]{1,128}",prefix):raise ValueError("invalid prefix")
        self.client=client;self.prefix=prefix.rstrip("/")
    def key(self,tenant,request):
        if any(not isinstance(v,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}",v) for v in (tenant,request)):raise ValueError("invalid identity")
        return self.prefix+"/"+tenant+"/"+request
    def acquire(self,tenant,request,ttl=30):
        if type(ttl) is not int or not 1<=ttl<=3600:raise ValueError("invalid ttl")
        key=self.key(tenant,request);token=secrets.token_hex(32)
        lease=self.client.lease(ttl);tx=self.client.transactions
        try:
            ok,_=self.client.transaction(compare=[tx.version(key)==0],success=[tx.put(key,token,lease=lease)],failure=[])
        except Exception:
            # Outcome may be unknown; expiry is the safe recovery mechanism.
            raise
        if not ok:
            lease.revoke();return None
        return token,lease
    def release(self,tenant,request,token):
        key=self.key(tenant,request);tx=self.client.transactions
        ok,_=self.client.transaction(compare=[tx.value(key)==token.encode()],success=[tx.delete(key)],failure=[])
        return ok
