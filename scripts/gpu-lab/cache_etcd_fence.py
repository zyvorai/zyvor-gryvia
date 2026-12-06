"""Ownership fencing using etcd key creation revisions."""
class FencedClaims:
    def __init__(self,claims):
        self.claims=claims
    def acquire(self,tenant,request,ttl=30):
        result=self.claims.acquire(tenant,request,ttl)
        if result is None:return None
        token,lease=result
        value,meta=self.claims.client.get(self.claims.key(tenant,request))
        if value!=token.encode() or meta is None:return None
        return token,lease,meta.create_revision
    def renew(self,tenant,request,token,lease):
        key=self.claims.key(tenant,request)
        value,_=self.claims.client.get(key)
        if value!=token.encode():return False
        replies=list(lease.refresh())
        value,_=self.claims.client.get(key)
        return bool(replies and all(r.TTL>0 for r in replies) and value==token.encode())
    def commit(self,tenant,request,token,fence,result):
        """Atomically publish result while ownership remains current."""
        if not isinstance(result,bytes) or len(result)>65536:raise ValueError("invalid result")
        key=self.claims.key(tenant,request);client=self.claims.client;tx=client.transactions
        out=key+"/result"
        ok,_=client.transaction(compare=[tx.value(key)==token.encode(),tx.create(key)==fence,tx.version(out)==0],success=[tx.put(out,result),tx.delete(key)],failure=[])
        return ok
