"""CAS quota ledger. Reservations persist until explicit release."""
import json,re
class Ledger:
    def __init__(self,client,prefix="/gryvia/quota/"):
        self.client=client;self.prefix=prefix
    def change(self,tenant,job,amount,limit,release=False):
        if any(not isinstance(v,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}",v) for v in (tenant,job)):raise ValueError("invalid identity")
        if type(amount) is not int or type(limit) is not int or amount<=0 or limit<0:raise ValueError("invalid quota")
        key=self.prefix+tenant;tx=self.client.transactions
        for _ in range(16):
            raw,meta=self.client.get(key);jobs=json.loads(raw) if raw else {}
            if release:
                if job not in jobs:return True
                del jobs[job]
            else:
                if job in jobs:return jobs[job]==amount
                if len(jobs)>=1024 or sum(jobs.values())+amount>limit:return False
                jobs[job]=amount
            compare=tx.mod(key)==meta.mod_revision if meta else tx.version(key)==0
            ok,_=self.client.transaction(compare=[compare],success=[tx.put(key,json.dumps(jobs,sort_keys=True))],failure=[])
            if ok:return True
        raise RuntimeError("quota contention")
