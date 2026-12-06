"""Caller-driven health checks using a known cache canary."""
import hashlib
import time
from cache_transfer import fetch

class PeerHealth:
    def __init__(self, threshold=3, cooldown=30, clock=time.monotonic):
        if type(threshold) is not int or threshold<1 or not 0<cooldown<=3600:
            raise ValueError("invalid breaker settings")
        self.threshold=threshold
        self.cooldown=cooldown
        self.clock=clock
        self.states={}
    def probe(self, origin, token, canary, reader=fetch):
        now=self.clock()
        old=self.states.get(origin,{})
        if now<old.get("retry_at",0):
            return dict(old)
        digest=hashlib.sha256(canary).hexdigest()
        try:
            result=reader(origin.rstrip("/")+"/cache/"+digest,trusted_origin=origin,token=token,digest=digest,max_bytes=len(canary),timeout=5)
            healthy=result==canary
        except (OSError,ValueError):
            healthy=False
        end=self.clock()
        failures=0 if healthy else old.get("failures",0)+1
        state=dict(healthy=healthy,timestamp=end,latency_ms=(end-now)*1000,failures=failures,retry_at=end+self.cooldown if failures>=self.threshold else 0)
        self.states[origin]=state
        return dict(state)
