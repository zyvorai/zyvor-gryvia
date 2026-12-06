"""Asynchronous device-to-host staging with explicit synchronization."""
from cache_tensor import validate
class Download:
    def __init__(self,tensor):
        import torch
        if not tensor.is_cuda or tensor.layout!=torch.strided:raise ValueError("dense GPU tensor required")
        self.dtype=str(tensor.dtype).removeprefix("torch.")
        self.shape=list(tensor.shape)
        validate(self.dtype,self.shape)
        self.source=tensor.detach().contiguous()
        self.host=torch.empty(self.shape,dtype=tensor.dtype,device="cpu",pin_memory=True)
        with torch.cuda.device(tensor.device):
            self.stream=torch.cuda.Stream(device=tensor.device)
            self.stream.wait_stream(torch.cuda.current_stream(tensor.device))
            self.event=torch.cuda.Event()
            with torch.cuda.stream(self.stream):
                self.host.copy_(self.source,non_blocking=True)
                self.event.record(self.stream)
    def ready(self):return self.event.query()
    def wait(self):
        import torch
        self.event.synchronize()
        self.source=None
        return self.dtype,self.shape,self.host.view(torch.uint8).numpy().tobytes()
    def __enter__(self):return self
    def __exit__(self,*args):self.event.synchronize()
    def __del__(self):
        if hasattr(self,"event"):self.event.synchronize()
