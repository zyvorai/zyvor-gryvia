"""Bounded workload throughput and latency aggregation."""
import math
def summarize(samples):
    if not 1<=len(samples)<=100000:raise ValueError("invalid sample count")
    if any(type(n) is not int or n<0 or not math.isfinite(s) or s<=0 for n,s in samples):raise ValueError("invalid sample")
    times=sorted(s for _,s in samples)
    return {"samples":len(samples),"tokens_per_second":sum(n for n,_ in samples)/sum(times),"p95_seconds":times[math.ceil(.95*len(times))-1]}
