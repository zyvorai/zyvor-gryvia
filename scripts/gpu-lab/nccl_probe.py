#!/usr/bin/env python3
"""Physical NCCL all-reduce correctness and throughput. Run with torchrun."""
import argparse
import json
import os
import time
import torch
import torch.distributed as dist

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--mib",type=int,default=16)
    p.add_argument("--iterations",type=int,default=20)
    a=p.parse_args()
    if not 1<=a.mib<=256 or not 1<=a.iterations<=100:
        p.error("invalid benchmark bounds")
    rank=int(os.environ["LOCAL_RANK"])
    if not torch.cuda.is_available() or rank>=torch.cuda.device_count():
        raise RuntimeError("CUDA device unavailable")
    torch.cuda.set_device(rank)
    dist.init_process_group("nccl")
    try:
        size=dist.get_world_size()
        if size<2:
            raise RuntimeError("at least two NCCL ranks required")
        x=torch.empty(a.mib*1024*1024//4,device="cuda",dtype=torch.float32)
        expected=size*(size+1)//2
        x.fill_(dist.get_rank()+1)
        dist.all_reduce(x)
        if not bool((x==expected).all()):
            raise RuntimeError("NCCL correctness mismatch")
        dist.barrier()
        elapsed=0
        for _ in range(a.iterations):
            x.fill_(dist.get_rank()+1)
            torch.cuda.synchronize()
            start=time.monotonic()
            dist.all_reduce(x)
            torch.cuda.synchronize()
            elapsed+=time.monotonic()-start
        if not bool((x==expected).all()):
            raise RuntimeError("NCCL correctness mismatch after benchmark")
        duration=torch.tensor(elapsed,device="cuda",dtype=torch.float64)
        dist.all_reduce(duration,op=dist.ReduceOp.MAX)
        if dist.get_rank()==0:
            seconds=duration.item()/a.iterations
            print(json.dumps({"schema":"gryvia.nccl/v1","ranks":size,"bytes":x.numel()*4,
                "seconds":seconds,"algorithm_gbps":x.numel()*4/seconds/1e9,
                "bus_gbps":x.numel()*4/seconds/1e9*2*(size-1)/size}),flush=True)
    finally:
        dist.destroy_process_group()

if __name__=="__main__":
    main()
