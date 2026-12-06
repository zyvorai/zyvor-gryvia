"""Explicit two-rank point-to-point GPU smoke test."""
import os
from datetime import timedelta
from cache_nccl_p2p import transfer
def main():
    import torch
    import torch.distributed as dist
    device=torch.device("cuda",int(os.environ["LOCAL_RANK"]))
    torch.cuda.set_device(device)
    dist.init_process_group("nccl",timeout=timedelta(seconds=60))
    try:
        if dist.get_world_size()!=2:raise RuntimeError("exactly two ranks required")
        rank=dist.get_rank()
        expected=torch.arange(4096,device=device,dtype=torch.float32)
        x=expected.clone() if rank==0 else torch.empty_like(expected)
        transfer(x,1-rank,send=rank==0)
        if not torch.equal(x,expected):raise RuntimeError("payload mismatch")
        dist.barrier()
        x=expected.clone() if rank==1 else torch.empty_like(expected)
        transfer(x,1-rank,send=rank==1)
        if not torch.equal(x,expected):raise RuntimeError("reverse payload mismatch")
        print("verified rank",rank)
    finally:dist.destroy_process_group()
if __name__=="__main__":main()
