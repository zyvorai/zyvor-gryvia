"""Model placement and safe eviction recommendations."""
def plan(workers,model,bytes_needed):
    if type(bytes_needed) is not int or bytes_needed<=0:raise ValueError("invalid size")
    candidates=[]
    for w in workers:
        if w.get("healthy") is not True:continue
        if model in w["loaded"]:candidates.append((0,0,w["id"],[]));continue
        free=w["free_bytes"];victims=[]
        for m in sorted(w["loaded"].values(),key=lambda m:(m["last_used"],m["id"])):
            if free>=bytes_needed:break
            if m["active"]==0 and not m.get("pinned") and m["bytes"]>0:free+=m["bytes"];victims.append(m["id"])
        if free>=bytes_needed:candidates.append((1,len(victims),w["id"],victims))
    if not candidates:return None
    _,_,worker,victims=min(candidates)
    return {"worker":worker,"evict":victims}
