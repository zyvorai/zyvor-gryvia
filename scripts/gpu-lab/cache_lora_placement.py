"""Adapter-aware placement and eviction recommendations."""
def rank(workers,adapter,bytes_needed):
    if type(bytes_needed) is not int or bytes_needed<0:raise ValueError("invalid size")
    rows=[]
    for w in workers:
        if w.get("healthy") is not True:continue
        hit=adapter in w["adapters"]
        if hit or w["free_bytes"]>=bytes_needed:rows.append((not hit,w["queue"],w["id"]))
    return [r[2] for r in sorted(rows)]
def evict(adapters,needed):
    if type(needed) is not int or needed<0:raise ValueError("invalid size")
    if not needed:return []
    out=[];total=0
    for a in sorted(adapters,key=lambda x:(x["last_used"],x["id"])):
        if a["active"] or a["bytes"]<=0:continue
        out.append(a["id"]);total+=a["bytes"]
        if total>=needed:return out
    return []
