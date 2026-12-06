"""Bounded prefill/decode handoff manifest with explicit compatibility."""
import hashlib
import json
import re

def manifest(model,layout,blocks):
    if not all(isinstance(v,str) and 0<len(v)<=512 for v in (model,layout)):raise ValueError("invalid model")
    if not isinstance(blocks,list) or not 1<=len(blocks)<=4096:raise ValueError("invalid blocks")
    if any(not isinstance(b,str) or not re.fullmatch("[0-9a-f]{64}",b) for b in blocks):raise ValueError("invalid digest")
    return {"version":1,"model":model,"layout":layout,"blocks":list(blocks)}

def restore(spec,transport,*,model,layout,max_bytes=256*1024*1024):
    if type(max_bytes) is not int or not 1<=max_bytes<=536870912:raise ValueError("invalid budget")
    if spec!=manifest(model,layout,spec["blocks"]):raise ValueError("incompatible handoff")
    blocks=[];total=0
    for digest in spec["blocks"]:
        data=transport.get(digest)
        if data is None:raise LookupError("missing block")
        if not isinstance(data,bytes) or hashlib.sha256(data).hexdigest()!=digest:raise ValueError("corrupt block")
        total+=len(data)
        if total>max_bytes:raise MemoryError("handoff budget exceeded")
        blocks.append(data)
    return blocks
