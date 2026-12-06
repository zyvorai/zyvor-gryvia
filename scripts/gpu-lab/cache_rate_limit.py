"""Process-local token bucket with bounded tenant state."""
import time,math
from threading import Lock
class Limiter:
    def __init__(self,rate,burst,max_tenants=10000,clock=time.monotonic):
        if not math.isfinite(rate) or not math.isfinite(burst) or rate<=0 or burst<1 or max_tenants<1:raise ValueError("invalid limits")
        self.rate=rate;self.burst=burst;self.max=max_tenants;self.clock=clock;self.rows={};self.lock=Lock()
    def allow(self,tenant):
        with self.lock:
            now=self.clock()
            if tenant not in self.rows and len(self.rows)>=self.max:return False
            tokens,last=self.rows.get(tenant,(self.burst,now))
            tokens=min(self.burst,tokens+max(0,now-last)*self.rate)
            ok=tokens>=1
            self.rows[tenant]=(tokens-int(ok),now)
            return ok
