"""Two or more dedicated local GPUs; spawn one rank per device with a timeout."""
import argparse
import json
import multiprocessing as mp
import struct
import time
from native_cuda import Driver
from native_nccl import Nccl,plan

def rank_worker(rank,world,uid,count,device=None):
    driver=Driver(rank if device is None else device)
    nccl=Nccl()
    driver.current()
    stream=driver.stream_create()
    ok=False
    try:
        nccl.init(uid,world,rank)
        for op in ("all_reduce","broadcast","all_gather","reduce_scatter"):
            send,recv=plan(op,count,world)
            a=driver.alloc(send*4)
            b=driver.alloc(recv*4)
            try:
                driver.write(a,struct.pack("<"+"f"*send,*([rank+1]*send)))
                nccl.collective(op,a,b,count,stream)
                driver.stream_sync(stream)
                actual=struct.unpack("<"+"f"*recv,driver.read(b,recv*4))
                total=world*(world+1)//2
                expected=([total]*recv if op in ("all_reduce","reduce_scatter")
                          else [1]*recv if op=="broadcast"
                          else [r+1 for r in range(world) for _ in range(count)])
                if list(actual)!=expected: raise RuntimeError(op+" mismatch")
            finally:
                driver.free(b)
                driver.free(a)
        ok=True
    finally:
        nccl.close(abort=not ok)
        driver.stream_destroy(stream)
        driver.close()

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--world",type=int,default=2)
    p.add_argument("--count",type=int,default=1024)
    p.add_argument("--timeout",type=int,default=120)
    args=p.parse_args()
    if not 2<=args.world<=8 or not 1<=args.timeout<=600:
        p.error("world must be 2..8 and timeout 1..600")
    for op in ("all_reduce","broadcast","all_gather","reduce_scatter"):
        plan(op,args.count,args.world)
    uid=Nccl().unique_id()
    ctx=mp.get_context("spawn")
    ranks=[ctx.Process(target=rank_worker,args=(r,args.world,uid,args.count)) for r in range(args.world)]
    started=[]
    deadline=time.monotonic()+args.timeout
    try:
        for proc in ranks:
            proc.start()
            started.append(proc)
        while any(proc.is_alive() for proc in started):
            if any(proc.exitcode not in (None,0) for proc in started):
                raise RuntimeError("NCCL rank failed")
            if time.monotonic()>=deadline:
                raise RuntimeError("NCCL validation timed out")
            time.sleep(.1)
        if any(proc.exitcode!=0 for proc in started):
            raise RuntimeError("NCCL rank failed")
        print(json.dumps({"schema":"gryvia.nccl-validation/v1","world":args.world,"count":args.count,"checks":["all_reduce","broadcast","all_gather","reduce_scatter"]}))
    finally:
        for proc in started:
            if proc.is_alive(): proc.kill()
        for proc in started: proc.join()

if __name__=="__main__": main()
