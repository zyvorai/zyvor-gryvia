"""Heuristic thermal trend warning, not a calibrated failure probability."""
import math
def assess(samples,limit=85,horizon=60):
    if len(samples)<3 or not math.isfinite(limit) or not math.isfinite(horizon) or horizon<0:raise ValueError("invalid trend")
    if any(not math.isfinite(t) or not math.isfinite(v) for t,v in samples) or any(b[0]<=a[0] for a,b in zip(samples,samples[1:])):raise ValueError("invalid samples")
    slope=(samples[-1][1]-samples[0][1])/(samples[-1][0]-samples[0][0])
    predicted=samples[-1][1]+max(0,slope)*horizon
    return {"temperature_slope":slope,"projected_temperature":predicted,"warning":predicted>=limit}
