"""Run explicitly using torchrun --nproc-per-node=2."""
import os
from datetime import timedelta
from cache_nccl_transfer import broadcast_bytes
def main():
    import torch
    import torch.distributed as dist
    rank=int(os.environ["LOCAL_RANK"])
    torch.cuda.set_device(rank)
    dist.init_process_group("nccl",timeout=timedelta(seconds=60))
    try:
        if dist.get_world_size()<2:raise RuntimeError("two ranks required")
        for payload in (b"",b"gryvia"*1024):
            result=broadcast_bytes(payload if dist.get_rank()==0 else None,0,torch.device("cuda",rank))
            if result!=payload:raise RuntimeError("payload mismatch")
        print("verified rank",dist.get_rank())
    finally:dist.destroy_process_group()
if __name__=="__main__":main()
