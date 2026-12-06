"""Run with torchrun --nproc-per-node=2."""
import os
from datetime import timedelta
from cache_nccl_tensor import broadcast
def main():
    import torch
    import torch.distributed as dist
    device=torch.device("cuda",int(os.environ["LOCAL_RANK"]))
    torch.cuda.set_device(device)
    dist.init_process_group("nccl",timeout=timedelta(seconds=60))
    try:
        if dist.get_world_size()<2:raise RuntimeError("two ranks required")
        x=torch.arange(1024,device=device,dtype=torch.float32) if dist.get_rank()==0 else torch.empty(1024,device=device)
        ptr=x.data_ptr()
        broadcast(x,0)
        if x.data_ptr()!=ptr or not torch.equal(x,torch.arange(1024,device=device,dtype=torch.float32)):raise RuntimeError("transfer mismatch")
        print("verified rank",dist.get_rank())
    finally:dist.destroy_process_group()
if __name__=="__main__":main()
