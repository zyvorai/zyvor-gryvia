"""Thread-safe process-local GPU and memory reservation ledger."""
import threading
from contextlib import contextmanager
class Quotas:
    def __init__(self,limits):
        self.limits=dict(limits);self.used={};self.lock=threading.Lock()
        for g,m in self.limits.values():
            if type(g) is not int or type(m) is not int or min(g,m)<0:raise ValueError("invalid quota")
    @contextmanager
    def reserve(self,tenant,gpus,memory):
        if any(type(x) is not int or x<0 for x in (gpus,memory)) or not (gpus or memory):raise ValueError("invalid reservation")
        with self.lock:
            g,m=self.used.get(tenant,(0,0));lg,lm=self.limits.get(tenant,(0,0))
            if g+gpus>lg or m+memory>lm:raise RuntimeError("quota exceeded")
            self.used[tenant]=(g+gpus,m+memory)
        try:yield
        finally:
            with self.lock:
                g,m=self.used[tenant];self.used[tenant]=(g-gpus,m-memory)
