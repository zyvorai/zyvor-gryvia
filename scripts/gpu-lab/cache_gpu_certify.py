"""Explicit per-device tensor arithmetic and memory round-trip checks."""
def certify(max_devices=64):
    import torch
    if not 1<=max_devices<=64:raise ValueError("invalid device limit")
    results=[]
    for index in range(min(torch.cuda.device_count(),max_devices)):
        device=torch.device("cuda",index)
        row={"index":index,"name":torch.cuda.get_device_name(index),"backend":"rocm" if torch.version.hip else "cuda","passed":False}
        try:
            x=torch.arange(4096,dtype=torch.float32,device=device)
            y=x*2+1
            torch.cuda.synchronize(device)
            expected=torch.arange(4096,dtype=torch.float32)*2+1
            row["passed"]=bool(torch.equal(y.cpu(),expected))
        except Exception as exc:row["error"]=type(exc).__name__
        results.append(row)
    return {"devices":results,"passed":bool(results) and all(r["passed"] for r in results),"scope":"arithmetic and host round-trip only"}
if __name__=="__main__":
    import json
    report=certify();print(json.dumps(report));raise SystemExit(0 if report["passed"] else 1)
