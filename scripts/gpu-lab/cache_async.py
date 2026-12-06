"""Explicit lifetime management for asynchronous GPU uploads."""
from cache_tensor import validate

class Upload:
    def __init__(self,dtype,shape,data,device="cuda"):
        import torch
        if len(data)!=validate(dtype,shape):raise ValueError("invalid tensor")
        target=torch.device(device)
        if target.type!="cuda":raise ValueError("CUDA or ROCm device required")
        self.host=torch.frombuffer(bytearray(data),dtype=getattr(torch,dtype)).reshape(shape).pin_memory()
        with torch.cuda.device(target):
            self.stream=torch.cuda.Stream(device=target)
            self.event=torch.cuda.Event()
            with torch.cuda.stream(self.stream):
                self.tensor=self.host.to(target,non_blocking=True)
                self.event.record(self.stream)
    def ready(self):
        return self.event.query()
    def wait(self):
        self.event.synchronize()
        self.host=None
        return self.tensor
    def __enter__(self):return self
    def __exit__(self,*args):self.wait()
    def __del__(self):
        if getattr(self,"host",None) is not None and hasattr(self,"event"):
            self.event.synchronize()
