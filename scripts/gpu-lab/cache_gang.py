"""Atomic process-local gang reservations."""
from threading import Lock
class Gang:
    def __init__(self,devices):
        self.free=set(devices);self.jobs={};self.lock=Lock()
    def reserve(self,job,count):
        if type(count) is not int or count<=0:raise ValueError("invalid count")
        with self.lock:
            if job in self.jobs:raise ValueError("duplicate job")
            if len(self.free)<count:return []
            ids=sorted(self.free)[:count];self.free.difference_update(ids);self.jobs[job]=ids
            return list(ids)
    def release(self,job):
        with self.lock:self.free.update(self.jobs.pop(job,[]))
