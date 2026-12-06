"""Stable tenant-scoped traffic splitting and rollout gates."""
import hashlib
def route(tenant,request,percent):
    if type(percent) is not int or not 0<=percent<=100:raise ValueError("invalid percent")
    key=repr((tenant,request)).encode()
    return "canary" if int.from_bytes(hashlib.sha256(key).digest()[:8],"big")%100<percent else "stable"
def gate(stable,canary,min_samples=100,max_error_delta=.01,max_latency_ratio=1.2):
    if min(stable["samples"],canary["samples"])<min_samples:return "hold"
    if canary["error_rate"]>stable["error_rate"]+max_error_delta or canary["p95"]>stable["p95"]*max_latency_ratio:return "rollback"
    return "advance_review"
