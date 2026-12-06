"""Two-rank NCCL bidirectional bandwidth benchmark."""
import os,time
from datetime import timedelta
from cache_nccl_batch import submit
def run(size=16777216,iterations=20):
    if type(size) is not int or not 1<=size<=134217728 or type(iterations) is not int or not 1<=iterations<=1000:raise ValueError("invalid benchmark")
    import torch
    import torch.distributed as dist
    device=torch.device("cuda",int(os.environ["LOCAL_RANK"]))
    torch.cuda.set_device(device)
    dist.init_process_group("nccl",timeout=timedelta(seconds=120))
    try:
        if dist.get_world_size()!=2:raise RuntimeError("two ranks required")
        rank=dist.get_rank();peer=1-rank
        src=torch.full((size,),rank+1,dtype=torch.uint8,device=device);dst=torch.empty_like(src)
        ops=[(src,peer,True),(dst,peer,False)] if rank==0 else [(dst,peer,False),(src,peer,True)]
        for _ in range(3):submit(ops).wait()
        torch.cuda.synchronize();dist.barrier()
        start=time.perf_counter()
        for _ in range(iterations):submit(ops).wait()
        torch.cuda.synchronize()
        elapsed=time.perf_counter()-start
        if not torch.all(dst==peer+1).item():raise RuntimeError("corrupt payload")
        t=torch.tensor([elapsed],dtype=torch.float64,device=device)
        dist.all_reduce(t,op=dist.ReduceOp.MAX);elapsed=t.item()
        return {"rank":rank,"bytes_per_direction":size,"iterations":iterations,"mean_ms":elapsed*1000/iterations,"aggregate_GBps":2*size*iterations/elapsed/1e9}
    finally:dist.destroy_process_group()
if __name__=="__main__":
    import argparse,json
    p=argparse.ArgumentParser();p.add_argument("--bytes",type=int,default=16777216);p.add_argument("--iterations",type=int,default=20)
    a=p.parse_args();print(json.dumps(run(a.bytes,a.iterations)))
