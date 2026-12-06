"""Deterministic retry placement across eligible workers."""
import hashlib
def candidates(request,workers,failed=()):
    if not isinstance(request,str) or not request:raise ValueError("invalid request")
    excluded=set(failed)
    return sorted(set(workers)-excluded,key=lambda w:(hashlib.sha256((request+"\0"+w).encode()).digest(),w),reverse=True)
