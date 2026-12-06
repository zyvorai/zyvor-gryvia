"""Nonblocking global and tenant concurrency admission."""
from threading import Lock
from contextlib import contextmanager
class Capacity:
    def __init__(self,total,per_tenant):
        if type(total) is not int or type(per_tenant) is not int or not 1<=per_tenant<=total:raise ValueError("invalid limits")
        self.total=total;self.per=per_tenant;self.active=0;self.rows={};self.lock=Lock()
    @contextmanager
    def acquire(self,tenant):
        with self.lock:
            ok=self.active<self.total and self.rows.get(tenant,0)<self.per
            if ok:self.active+=1;self.rows[tenant]=self.rows.get(tenant,0)+1
        try:yield ok
        finally:
            if ok:
                with self.lock:
                    self.active-=1;self.rows[tenant]-=1
                    if not self.rows[tenant]:del self.rows[tenant]
