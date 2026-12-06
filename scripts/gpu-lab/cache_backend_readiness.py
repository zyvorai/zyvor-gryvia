"""Thread-safe readiness snapshots for externally probed backends."""
import time
from threading import Lock
class Readiness:
    def __init__(self,names,max_age=30,clock=time.monotonic):
        self.rows=dict.fromkeys(names);self.max_age=max_age;self.clock=clock;self.lock=Lock()
    def record(self,name,healthy):
        with self.lock:
            if name not in self.rows:raise KeyError(name)
            self.rows[name]=(bool(healthy),self.clock())
    def snapshot(self):
        with self.lock:
            now=self.clock()
            return {k:bool(v and v[0] and 0<=now-v[1]<=self.max_age) for k,v in self.rows.items()}
    def ready(self):return any(self.snapshot().values())
