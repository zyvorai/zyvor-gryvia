"""Lease-backed worker discovery using an authenticated etcd client."""
import json,re
class Workers:
    def __init__(self,client,prefix="/gryvia/workers/"):
        self.client=client;self.prefix=prefix
    def register(self,worker,role,models,ttl=30):
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}",worker) or role not in ("prefill","decode") or not 1<=ttl<=300:raise ValueError("invalid worker")
        if not isinstance(models,list) or not models or len(models)>128 or any(not isinstance(m,str) or not 1<=len(m)<=256 for m in models):raise ValueError("invalid models")
        lease=self.client.lease(ttl);key=self.prefix+worker;tx=self.client.transactions
        ok,_=self.client.transaction(compare=[tx.version(key)==0],success=[tx.put(key,json.dumps({"worker":worker,"role":role,"models":models}),lease=lease)],failure=[])
        if not ok:lease.revoke();return None
        return lease
    def discover(self,role,model):
        rows=[]
        for value,_ in self.client.get_prefix(self.prefix):
            try:
                row=json.loads(value)
                if row["role"]==role and model in row["models"]:rows.append(row["worker"])
            except (ValueError,KeyError,TypeError):continue
        return sorted(set(rows))
