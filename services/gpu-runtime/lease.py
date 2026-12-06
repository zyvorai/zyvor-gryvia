"""Process-scoped monotonic lease gate. Never reassign a worker to another tenant."""
import time
import threading

class Lease:
    def __init__(self, engine, seconds, clock=time.monotonic):
        if type(seconds) is not int or not 1<=seconds<=86400:
            raise ValueError("invalid lease duration")
        self.engine=engine
        self.clock=clock
        self.deadline=clock()+seconds
        self.lock=threading.Lock()
        self.closed=False

    def execute(self, req):
        with self.lock:
            if self.closed or self.clock()>=self.deadline:
                self.closed=True
                raise RuntimeError("lease expired")
            result=self.engine.execute(req)
            if self.clock()>=self.deadline:
                self.closed=True
                raise RuntimeError("lease expired")
            return result
