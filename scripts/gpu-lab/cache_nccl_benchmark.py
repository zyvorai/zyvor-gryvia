"""Opt-in torchrun collective bandwidth benchmark."""
import os
import time
from datetime import timedelta
def benchmark(size=16*1024*1024,iterations=20):
    if type(size) is not int or not 4<=size<=268435456 or size%4 or type(iterations) is not int or not 1<=iterations<=1000:raise ValueError("invalid benchmark")
    import torch
    import torch.distributed as dist
    torch.cuda.set_device(int(os.environ["LOCAL_RANK"]))
    dist.init_process_group("nccl",timeout=timedelta(seconds=120))
    try:
        world=dist.get_world_size()
        if world<2:raise RuntimeError("two ranks required")
        x=torch.zeros(size//4,device="cuda",dtype=torch.float32)
        for _ in range(3):dist.all_reduce(x)
        torch.cuda.synchronize();dist.barrier()
        start=time.perf_counter()
        for _ in range(iterations):dist.all_reduce(x)
        torch.cuda.synchronize()
        elapsed=time.perf_counter()-start
        t=torch.tensor([elapsed],device="cuda",dtype=torch.float64)
        dist.all_reduce(t,op=dist.ReduceOp.MAX)
        elapsed=t.item()
        return {"world":world,"rank":dist.get_rank(),"bytes":size,"iterations":iterations,"mean_ms":elapsed*1000/iterations,"algorithm_gbps":size*iterations/elapsed/1e9,"bus_gbps":size*iterations/elapsed/1e9*2*(world-1)/world}
    finally:dist.destroy_process_group()
if __name__=="__main__":
    import argparse,json
    p=argparse.ArgumentParser();p.add_argument("--bytes",type=int,default=16777216);p.add_argument("--iterations",type=int,default=20)
    a=p.parse_args();print(json.dumps(benchmark(a.bytes,a.iterations)))
