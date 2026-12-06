"""Advisory cost-aware eviction and tier placement."""
import math

def eviction_plan(entries, bytes_needed, now):
    if type(bytes_needed) is not int or bytes_needed<0 or not math.isfinite(now):raise ValueError("invalid request")
    if bytes_needed==0:return {"victims":[],"bytes":0,"satisfied":True}
    candidates=[]
    seen=set()
    for e in entries:
        k=e["key"]; size=e["bytes"]; hits=e.get("hits",0); cost=e.get("reload_ms",1); touched=e["touched"]
        if k in seen or type(size) is not int or size<=0 or any(not math.isfinite(v) or v<0 for v in (hits,cost,touched)):raise ValueError("invalid entry")
        seen.add(k)
        if e.get("pinned"):continue
        age=max(0,now-touched)
        score=(1+hits)*(1+cost)/size/(1+age)
        candidates.append((score,k,size))
    victims=[]; total=0
    for _,k,size in sorted(candidates):
        victims.append(k);total+=size
        if total>=bytes_needed:break
    return {"victims":victims,"bytes":total,"satisfied":total>=bytes_needed}

def tier(size, free, *, reserve=0):
    if type(size) is not int or size<=0 or type(reserve) is not int or reserve<0:raise ValueError("invalid size")
    for name in ("gpu","cpu","disk"):
        available=free.get(name,0)
        if type(available) is not int or available<0:raise ValueError("invalid capacity")
        if available>=size+(reserve if name=="gpu" else 0):return name
    return None
