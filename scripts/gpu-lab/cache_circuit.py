"""Thread-safe circuit breaker with single half-open probe."""
from threading import Lock
import time
class Circuit:
    def __init__(self,threshold=3,cooldown=30,clock=time.monotonic):
        if threshold<1 or cooldown<=0:raise ValueError("invalid limits")
        self.threshold=threshold;self.cooldown=cooldown;self.clock=clock;self.failures=0;self.until=None;self.probe=False;self.lock=Lock()
    def allow(self):
        with self.lock:
            if self.until is None:return True
            if self.clock()<self.until or self.probe:return False
            self.probe=True;return True
    def record(self,success):
        with self.lock:
            if self.until is not None and not self.probe:return
            if success:self.failures=0;self.until=None
            else:
                self.failures+=1
                if self.failures>=self.threshold:self.until=self.clock()+self.cooldown
            self.probe=False
