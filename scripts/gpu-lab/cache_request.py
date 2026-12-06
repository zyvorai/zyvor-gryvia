"""Bounded, thread-safe in-process inference handoff coordinator."""
import time
import secrets
from threading import RLock
from copy import deepcopy

class Coordinator:
    def __init__(self,capacity=1024,ttl=120,clock=time.monotonic):
        if not 1<=capacity<=65536 or not 1<=ttl<=3600:raise ValueError("invalid limits")
        self.capacity=capacity;self.ttl=ttl;self.clock=clock
        self.lock=RLock();self.requests={}
    def _purge(self):
        now=self.clock()
        for k in list(self.requests):
            if self.requests[k]["expires"]<=now:del self.requests[k]
    def create(self,tenant,model):
        if not all(isinstance(v,str) and 0<len(v)<=256 for v in (tenant,model)):raise ValueError("invalid identity")
        with self.lock:
            self._purge()
            if len(self.requests)>=self.capacity:raise OverflowError("coordinator full")
            k=secrets.token_hex(16)
            self.requests[k]=dict(tenant=tenant,model=model,state="prefill",expires=self.clock()+self.ttl)
            return k
    def _get(self,tenant,k):
        self._purge()
        r=self.requests.get(k)
        if r is None or r["tenant"]!=tenant:raise KeyError("request unavailable")
        return r
    def publish(self,tenant,k,spec):
        from cache_handoff import manifest
        with self.lock:
            r=self._get(tenant,k)
            if r["state"]!="prefill" or spec!=manifest(r["model"],spec["layout"],spec["blocks"]):raise ValueError("invalid handoff")
            r.update(state="ready",manifest=deepcopy(spec))
    def claim(self,tenant,k):
        with self.lock:
            r=self._get(tenant,k)
            if r["state"]!="ready":raise ValueError("not ready")
            lease=secrets.token_hex(16)
            r.update(state="decode",lease=lease)
            return lease,deepcopy(r["manifest"])
    def finish(self,tenant,k,lease,success):
        with self.lock:
            r=self._get(tenant,k)
            if r["state"]!="decode" or r["lease"]!=lease:raise ValueError("invalid lease")
            r.update(state="done" if success else "ready")
            del r["lease"]
    def cancel(self,tenant,k):
        with self.lock:
            self._get(tenant,k)
            del self.requests[k]
