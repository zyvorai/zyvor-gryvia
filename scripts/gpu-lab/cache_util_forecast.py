"""Exponential smoothing of bounded GPU utilization."""
import math
def forecast(samples,alpha=.3):
    if not samples or not 0<alpha<=1 or any(not math.isfinite(x) or not 0<=x<=100 for x in samples):raise ValueError("invalid samples")
    value=samples[0]
    for x in samples[1:]:value=alpha*x+(1-alpha)*value
    return value
