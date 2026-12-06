"""Run with torchrun --nproc-per-node=2."""
import os
from datetime import timedelta
from cache_nccl_batch import submit
def main():
    import torch
    import torch.distributed as dist
    device=torch.device("cuda",int(os.environ["LOCAL_RANK"]))
    torch.cuda.set_device(device)
    dist.init_process_group("nccl",timeout=timedelta(seconds=60))
    try:
        if dist.get_world_size()!=2:raise RuntimeError("two ranks required")
        rank=dist.get_rank();peer=1-rank
        src=torch.full((1024,),rank+1,device=device)
        dst=torch.empty_like(src)
        ops=[(src,peer,True),(dst,peer,False)] if rank==0 else [(dst,peer,False),(src,peer,True)]
        pending=submit(ops);pending.wait()
        if not torch.all(dst==peer+1).item():raise RuntimeError("payload mismatch")
        print("verified rank",rank)
    finally:dist.destroy_process_group()
if __name__=="__main__":main()
