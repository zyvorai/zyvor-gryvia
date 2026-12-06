"""Collective GPU byte transfer on an existing NCCL process group.
All ranks must call in the same order with identical source and limits.
"""
import hashlib
def broadcast_bytes(data,source,device,max_bytes=64*1024*1024):
    import torch
    import torch.distributed as dist
    if not dist.is_initialized() or dist.get_backend()!="nccl":raise RuntimeError("NCCL group required")
    if type(source) is not int or not 0<=source<dist.get_world_size() or type(max_bytes) is not int or not 1<=max_bytes<=268435456:raise ValueError("invalid transfer configuration")
    sender=dist.get_rank()==source
    valid=isinstance(data,bytes) and len(data)<=max_bytes if sender else True
    length=torch.tensor([len(data) if sender and valid else (-1 if sender else 0)],device=device,dtype=torch.int64)
    dist.broadcast(length,src=source)
    n=length.item()
    if not 0<=n<=max_bytes:raise ValueError("invalid payload length")
    if sender:
        raw=bytearray(hashlib.sha256(data).digest()+data)
        tensor=torch.frombuffer(raw,dtype=torch.uint8).to(device)
    else:tensor=torch.empty(n+32,dtype=torch.uint8,device=device)
    dist.broadcast(tensor,src=source)
    raw=bytes(tensor.cpu().numpy())
    payload=raw[32:]
    if hashlib.sha256(payload).digest()!=raw[:32]:raise IOError("integrity failure")
    return payload
