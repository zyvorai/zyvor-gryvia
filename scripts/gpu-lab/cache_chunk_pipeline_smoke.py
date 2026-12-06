"""Two-rank chunked GPU transfer test."""
import os
from datetime import timedelta
from cache_chunk_pipeline import transfer
def main():
    import torch
    import torch.distributed as dist
    device=torch.device("cuda",int(os.environ["LOCAL_RANK"]))
    torch.cuda.set_device(device)
    dist.init_process_group("nccl",timeout=timedelta(seconds=60))
    try:
        if dist.get_world_size()!=2:raise RuntimeError("two ranks required")
        rank=dist.get_rank()
        expected=torch.arange(32771,device=device,dtype=torch.int32)
        tensor=expected.clone() if rank==0 else torch.empty_like(expected)
        transfer(tensor,1-rank,send=rank==0,chunk_bytes=4096,window=4)
        if not torch.equal(tensor,expected):raise RuntimeError("payload mismatch")
        print("verified rank",rank)
    finally:dist.destroy_process_group()
if __name__=="__main__":main()
