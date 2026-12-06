"""Atomic leased GPU group reservations using etcd transactions."""
import re,secrets
class Gang:
    def __init__(self,client,prefix="/gryvia/gang/"):
        self.client=client;self.prefix=prefix
    def reserve(self,devices,ttl=30):
        if not 1<=len(devices)<=64 or len(set(devices))!=len(devices) or any(not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}",d) for d in devices):raise ValueError("invalid devices")
        if type(ttl) is not int or not 1<=ttl<=3600:raise ValueError("invalid ttl")
        keys=[self.prefix+d for d in sorted(devices)]
        lease=self.client.lease(ttl);tx=self.client.transactions;token=secrets.token_hex(32)
        ok,_=self.client.transaction(compare=[tx.version(k)==0 for k in keys],success=[tx.put(k,token,lease=lease) for k in keys],failure=[])
        if not ok:lease.revoke();return None
        return token,lease
