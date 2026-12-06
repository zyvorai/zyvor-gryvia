"""Optional PyTorch CPU/CUDA/ROCm staging adapter."""
import sys
from cache_tensor import validate

def export_tensor(tensor):
    import torch
    if sys.byteorder!="little":raise ValueError("little endian host required")
    dtype=str(tensor.dtype).removeprefix("torch.")
    shape=list(tensor.shape)
    validate(dtype,shape)
    if tensor.layout!=torch.strided:raise ValueError("dense tensor required")
    host=tensor.detach().to("cpu").contiguous()
    return dtype,shape,host.view(torch.uint8).numpy().tobytes()

def import_tensor(dtype,shape,data,device="cpu",*,pinned=False,non_blocking=False):
    import torch
    if sys.byteorder!="little" or len(data)!=validate(dtype,shape):raise ValueError("invalid tensor")
    if non_blocking:raise ValueError("asynchronous transfer requires explicit lifetime management")
    host=torch.frombuffer(bytearray(data),dtype=getattr(torch,dtype)).reshape(shape)
    if pinned:host=host.pin_memory()
    return host.to(device)
