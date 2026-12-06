"""Matched point-to-point GPU tensor transfer on an initialized NCCL group.
Both endpoints must agree on shape, dtype and operation order.
"""
def transfer(tensor,peer,*,send):
    import torch
    import torch.distributed as dist
    if not dist.is_initialized() or dist.get_backend()!="nccl":raise RuntimeError("NCCL required")
    if type(peer) is not int or not 0<=peer<dist.get_world_size() or peer==dist.get_rank():raise ValueError("invalid peer")
    if type(send) is not bool or not isinstance(tensor,torch.Tensor) or not tensor.is_cuda or not tensor.is_contiguous() or not 0<tensor.numel()*tensor.element_size()<=268435456:raise ValueError("invalid tensor")
    if send:dist.send(tensor,dst=peer)
    else:dist.recv(tensor,src=peer)
    return tensor
