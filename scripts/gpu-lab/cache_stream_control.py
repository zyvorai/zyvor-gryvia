"""Cooperative stream cancellation and bounded output accounting."""
from threading import Event,Lock
class Stream:
    def __init__(self,max_bytes):
        if type(max_bytes) is not int or max_bytes<=0:raise ValueError("invalid limit")
        self.limit=max_bytes;self.total=0;self.cancelled=Event();self.lock=Lock()
    def cancel(self):
        with self.lock:self.cancelled.set()
    def accept(self,chunk):
        if not isinstance(chunk,bytes):raise TypeError("bytes required")
        with self.lock:
            if self.cancelled.is_set():return False
            if self.total+len(chunk)>self.limit:self.cancelled.set();return False
            self.total+=len(chunk);return True
