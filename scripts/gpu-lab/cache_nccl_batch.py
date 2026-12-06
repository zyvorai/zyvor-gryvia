"""Matched asynchronous NCCL transfers. Caller must match peer order and metadata."""
class Pending:
    def __init__(self,works,buffers):
        self.works=works;self.buffers=buffers
    def wait(self):
        for work in self.works:work.wait()
        return self.buffers
def submit(operations):
    import torch
    import torch.distributed as dist
    if not dist.is_initialized() or dist.get_backend()!="nccl":raise RuntimeError("NCCL required")
    if not 1<=len(operations)<=64:raise ValueError("invalid batch")
    ops=[];buffers=[];total=0;device=None
    for tensor,peer,send in operations:
        if type(peer) is not int or not 0<=peer<dist.get_world_size() or peer==dist.get_rank() or type(send) is not bool:raise ValueError("invalid peer")
        if not isinstance(tensor,torch.Tensor) or not tensor.is_cuda or not tensor.is_contiguous() or not tensor.numel():raise ValueError("invalid tensor")
        if device is None:device=tensor.device
        if tensor.device!=device:raise ValueError("mixed devices")
        total+=tensor.numel()*tensor.element_size()
        if total>268435456:raise ValueError("batch too large")
        ops.append(dist.P2POp(dist.isend if send else dist.irecv,tensor,peer))
        buffers.append(tensor)
    return Pending(dist.batch_isend_irecv(ops),buffers)
