"""Bounded GPU buffer pool; callers must finish all use before release."""
from threading import RLock
from cache_tensor import validate

class Pool:
    def __init__(self,capacity,device="cuda"):
        import torch
        if type(capacity) is not int or capacity<=0:raise ValueError("invalid capacity")
        self.device=torch.device(device)
        if self.device.type!="cuda":raise ValueError("GPU required")
        self.capacity=capacity
        self.used=0
        self.free=[]
        self.active={}
        self.lock=RLock()
    def acquire(self,dtype,shape):
        import torch
        size=validate(dtype,shape)
        with self.lock:
            for i,(t,n) in enumerate(self.free):
                if str(t.dtype)=="torch."+dtype and list(t.shape)==list(shape):
                    self.free.pop(i);self.active[id(t)]=(t,n);return t
            while self.free and self.used+size>self.capacity:
                _,n=self.free.pop(0);self.used-=n
            if self.used+size>self.capacity:raise MemoryError("pool capacity exceeded")
            t=torch.empty(shape,dtype=getattr(torch,dtype),device=self.device)
            self.used+=size;self.active[id(t)]=(t,size)
            return t
    def release(self,t):
        import torch
        with self.lock:
            if id(t) not in self.active:raise ValueError("unknown buffer")
            torch.cuda.synchronize(t.device)
            t.zero_()
            torch.cuda.synchronize(t.device)
            self.free.append(self.active.pop(id(t)))
    def trim(self):
        with self.lock:
            self.used-=sum(n for _,n in self.free)
            self.free.clear()
