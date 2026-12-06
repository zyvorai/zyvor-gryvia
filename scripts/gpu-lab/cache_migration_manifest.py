"""Checkpoint migration compatibility and integrity planning, not live migration."""
import re
def plan(source,target,blocks):
    for key in ("model","layout","dtype","engine_revision","parallelism"):
        if key not in source or key not in target or source[key]!=target[key]:raise ValueError("incompatible "+key)
    if not isinstance(blocks,list) or len(blocks)>65536:raise ValueError("invalid blocks")
    seen=set();total=0;out=[]
    for digest,size in blocks:
        if not isinstance(digest,str) or not re.fullmatch("[0-9a-f]{64}",digest) or type(size) is not int or not 0<size<=268435456:raise ValueError("invalid block")
        if digest in seen:raise ValueError("duplicate block")
        seen.add(digest);total+=size;out.append({"digest":digest,"bytes":size})
    return {"blocks":out,"bytes":total,"live":False}
