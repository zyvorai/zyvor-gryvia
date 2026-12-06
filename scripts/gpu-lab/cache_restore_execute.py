"""Validate all checkpoint blocks before invoking a caller-owned restore."""
import hashlib
def restore(plan,fetch,apply,*,max_bytes=268435456):
    blocks=plan["blocks"]
    if sum(b["bytes"] for b in blocks)>max_bytes:raise ValueError("restore budget exceeded")
    data=[]
    for b in blocks:
        payload=fetch(b["digest"])
        if not isinstance(payload,bytes) or len(payload)!=b["bytes"] or hashlib.sha256(payload).hexdigest()!=b["digest"]:raise ValueError("invalid checkpoint block")
        data.append(payload)
    return apply(data)
