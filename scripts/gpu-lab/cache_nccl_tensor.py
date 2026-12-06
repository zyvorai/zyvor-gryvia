"""GPU-resident tensor broadcast with collective preflight.
All ranks must supply the same source, shape and dtype, on their local GPU.
"""
def broadcast(tensor,source):
    import torch
    import torch.distributed as dist
    if not dist.is_initialized() or dist.get_backend()!="nccl":raise RuntimeError("NCCL required")
    if type(source) is not int or not 0<=source<dist.get_world_size():raise ValueError("invalid source")
    if not isinstance(tensor,torch.Tensor) or not tensor.is_cuda:raise ValueError("CUDA tensor required")
    valid=tensor.is_contiguous() and tensor.numel()>0 and tensor.numel()*tensor.element_size()<=268435456
    flag=torch.tensor([int(valid)],device=tensor.device,dtype=torch.int32)
    dist.all_reduce(flag,op=dist.ReduceOp.MIN)
    if not flag.item():raise ValueError("invalid buffer on a rank")
    import hashlib
    signature=hashlib.sha256(repr((tuple(tensor.shape),str(tensor.dtype),source)).encode()).digest()
    sig=torch.tensor(list(signature),device=tensor.device,dtype=torch.int32)
    low=sig.clone();high=sig.clone()
    dist.all_reduce(low,op=dist.ReduceOp.MIN);dist.all_reduce(high,op=dist.ReduceOp.MAX)
    if not torch.equal(low,high):raise ValueError("collective tensor mismatch")
    dist.broadcast(tensor,src=source)
    return tensor
