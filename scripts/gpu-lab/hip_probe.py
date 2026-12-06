"""Run inside a ROCm PyTorch image; fail if HIP or devices are unavailable."""
import json
import argparse
import time

def run(min_gpus):
    import torch
    if not torch.version.hip or not torch.cuda.is_available():
        raise RuntimeError("ROCm GPU runtime unavailable")
    if torch.cuda.device_count()<min_gpus:
        raise RuntimeError("insufficient visible GPUs")
    results=[]
    for i in range(torch.cuda.device_count()):
        device=f"cuda:{i}"
        x=torch.ones((512,512),device=device,dtype=torch.float32)
        torch.cuda.synchronize(i)
        start=time.monotonic()
        y=x@x
        torch.cuda.synchronize(i)
        elapsed=time.monotonic()-start
        if not torch.all(y==512).item():
            raise RuntimeError("matrix verification failed")
        data=torch.arange(65536,dtype=torch.int32)
        if not torch.equal(data,data.to(device).cpu()):
            raise RuntimeError("memory verification failed")
        results.append(dict(index=i,name=torch.cuda.get_device_name(i),seconds=elapsed))
    return dict(hip_version=torch.version.hip,devices=results,compute_probe_passed=True)

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--min-gpus",type=int,default=1)
    a=p.parse_args()
    if not 1<=a.min_gpus<=64:p.error("invalid GPU count")
    print(json.dumps(run(a.min_gpus)))
