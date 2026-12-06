"""Opt-in multi-process GPU collective smoke test, launched with torchrun."""
import os
from datetime import timedelta
def run():
    import torch
    import torch.distributed as dist
    rank=int(os.environ["LOCAL_RANK"])
    torch.cuda.set_device(rank)
    dist.init_process_group("nccl",timeout=timedelta(seconds=60))
    try:
        world=dist.get_world_size()
        if world<2:raise RuntimeError("at least two ranks required")
        x=torch.tensor([dist.get_rank()+1],device="cuda",dtype=torch.int64)
        dist.all_reduce(x)
        expected=world*(world+1)//2
        if x.item()!=expected:raise RuntimeError("collective mismatch")
        return {"rank":dist.get_rank(),"world":world,"verified":True}
    finally:dist.destroy_process_group()
if __name__=="__main__":
    import json
    print(json.dumps(run()))
