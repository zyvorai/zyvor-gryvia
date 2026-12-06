"""Capacity planning helpers; all memory quantities are bytes."""
import math
def fit(devices,request):
    memory=request["memory"];count=request["count"]
    if type(memory) is not int or type(count) is not int or min(memory,count)<=0:raise ValueError("invalid request")
    eligible=[d for d in devices if d.get("healthy") is True and d["free_memory"]>=memory and (not request.get("model") or d["model"]==request["model"])]
    eligible.sort(key=lambda d:(d["free_memory"]-memory,d["id"]))
    return [d["id"] for d in eligible[:count]] if len(eligible)>=count else []
def forecast(samples,horizon):
    if len(samples)<2 or not math.isfinite(horizon) or horizon<0:raise ValueError("invalid forecast")
    if any(not math.isfinite(t) or not math.isfinite(v) or v<0 for t,v in samples):raise ValueError("invalid samples")
    if any(b[0]<=a[0] for a,b in zip(samples,samples[1:])):raise ValueError("unordered samples")
    slope=(samples[-1][1]-samples[0][1])/(samples[-1][0]-samples[0][0])
    return max(0,samples[-1][1]+slope*horizon)
