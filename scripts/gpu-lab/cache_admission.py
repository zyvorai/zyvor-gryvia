"""Bounded tenant concurrency admission."""
from threading import RLock
from contextlib import contextmanager
class Admission:
    def __init__(self,total,per_tenant):
        if type(total) is not int or type(per_tenant) is not int or not 1<=per_tenant<=total:raise ValueError("invalid limits")
        self.total=total;self.per_tenant=per_tenant;self.active={};self.count=0;self.lock=RLock()
    @contextmanager
    def admit(self,tenant):
        if not isinstance(tenant,str) or not 0<len(tenant)<=256:raise ValueError("invalid tenant")
        with self.lock:
            if self.count>=self.total or self.active.get(tenant,0)>=self.per_tenant:raise OverflowError("admission capacity exceeded")
            self.active[tenant]=self.active.get(tenant,0)+1;self.count+=1
        try:yield
        finally:
            with self.lock:
                self.active[tenant]-=1;self.count-=1
                if not self.active[tenant]:del self.active[tenant]
