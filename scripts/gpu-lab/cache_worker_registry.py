"""In-process worker registry with expiring reservations."""
import time
import secrets
from threading import RLock

class Registry:
    def __init__(self,ttl=30,capacity=4096,clock=time.monotonic):
        if not 1<=ttl<=3600 or not 1<=capacity<=65536:raise ValueError("invalid limits")
        self.ttl=ttl;self.capacity=capacity;self.clock=clock
        self.workers={};self.lock=RLock()
    def _purge(self):
        now=self.clock()
        for name in list(self.workers):
            if self.workers[name]["expires"]<=now:del self.workers[name]
    def register(self,name,role,models,slots):
        if not isinstance(name,str) or not 0<len(name)<=256 or role not in ("prefill","decode") or type(slots) is not int or not 1<=slots<=4096:raise ValueError("invalid worker")
        if not isinstance(models,(list,tuple)) or not 1<=len(models)<=256 or any(not isinstance(m,str) or not 0<len(m)<=512 for m in models):raise ValueError("invalid models")
        with self.lock:
            self._purge()
            if name in self.workers or len(self.workers)>=self.capacity:raise ValueError("worker unavailable")
            token=secrets.token_hex(32)
            self.workers[name]=dict(role=role,models=set(models),slots=slots,leases=set(),token=token,expires=self.clock()+self.ttl)
            return token
    def heartbeat(self,name,token):
        with self.lock:
            self._purge()
            w=self.workers.get(name)
            if w is None or not secrets.compare_digest(w["token"],token):raise KeyError("worker unavailable")
            w["expires"]=self.clock()+self.ttl
    def reserve(self,role,model):
        with self.lock:
            self._purge()
            candidates=[(len(w["leases"])/w["slots"],name,w) for name,w in self.workers.items() if w["role"]==role and model in w["models"] and len(w["leases"])<w["slots"]]
            if not candidates:return None
            _,name,w=min(candidates,key=lambda x:(x[0],x[1]))
            lease=secrets.token_hex(16);w["leases"].add(lease)
            return name,lease
    def release(self,name,lease):
        with self.lock:
            self._purge()
            w=self.workers.get(name)
            if w is None or lease not in w["leases"]:return False
            w["leases"].remove(lease);return True
