"""Windowed NCCL transfers of contiguous GPU buffers.
Peers must agree on byte count, window, chunk size and direction.
"""
from cache_transfer_plan import chunks
from cache_nccl_batch import submit
def transfer(tensor,peer,*,send,chunk_bytes=16777216,window=4):
    import torch
    if not isinstance(tensor,torch.Tensor) or not tensor.is_cuda or not tensor.is_contiguous():raise ValueError("invalid tensor")
    if type(window) is not int or not 1<=window<=64 or type(chunk_bytes) is not int or not 4096<=chunk_bytes<=268435456 or window*chunk_bytes>268435456:raise ValueError("invalid window")
    raw=tensor.detach().view(-1).view(torch.uint8)
    plan=chunks(raw.numel(),chunk_bytes)
    for start in range(0,len(plan),window):
        ops=[(raw.narrow(0,offset,size),peer,send) for offset,size in plan[start:start+window]]
        submit(ops).wait()
    return tensor
