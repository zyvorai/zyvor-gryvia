#!/usr/bin/env python3
"""Bounded pinned host/device transfer benchmark with exact data verification."""
import argparse
import json
import time

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--mib",type=int,default=64)
    p.add_argument("--iterations",type=int,default=10)
    p.add_argument("--min-gpus",type=int,default=1)
    a=p.parse_args()
    if not 1<=a.mib<=256 or not 1<=a.iterations<=100 or not 1<=a.min_gpus<=64:
        p.error("invalid benchmark bounds")
    import torch
    if not torch.cuda.is_available() or torch.cuda.device_count()<a.min_gpus:
        raise RuntimeError("CUDA allocation unavailable")
    n=a.mib*1024*1024//4
    source=torch.arange(n,dtype=torch.int32).pin_memory()
    dest=torch.empty_like(source,pin_memory=True)
    results=[]
    for index in range(a.min_gpus):
        device=torch.device("cuda",index)
        target=torch.empty(n,dtype=torch.int32,device=device)
        target.copy_(source,non_blocking=True)
        torch.cuda.synchronize(device)
        timings={}
        for name,copy in (
            ("host_to_device",lambda:target.copy_(source,non_blocking=True)),
            ("device_to_host",lambda:dest.copy_(target,non_blocking=True)),
        ):
            torch.cuda.synchronize(device)
            start=time.perf_counter()
            for _ in range(a.iterations):
                copy()
                torch.cuda.synchronize(device)
            elapsed=time.perf_counter()-start
            if elapsed<=0:
                raise RuntimeError("invalid timing")
            timings[name+"_GBps"]=n*4*a.iterations/elapsed/1e9
        if not torch.equal(source,dest):
            raise RuntimeError("GPU transfer integrity failure")
        results.append({"index":index,"device":torch.cuda.get_device_name(device),**timings})
    print(json.dumps({"schema":"gryvia.transfer/v1","bytes":n*4,"iterations":a.iterations,"devices":results},allow_nan=False))

if __name__=="__main__":
    main()
