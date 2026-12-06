"""Cooperative lease renewal; consumers must honor the lost event."""
import threading
class LeaseLoop:
    def __init__(self,renew,interval=5):
        if not 0<interval<=60:raise ValueError("invalid interval")
        self.renew=renew;self.interval=interval;self.stop=threading.Event();self.lost=threading.Event()
        self.thread=threading.Thread(target=self.run,daemon=True)
    def run(self):
        while not self.stop.wait(self.interval):
            try:
                if self.renew():continue
            except Exception:pass
            self.lost.set();return
    def __enter__(self):
        self.thread.start();return self
    def __exit__(self,*args):
        self.stop.set();self.thread.join(timeout=self.interval)
