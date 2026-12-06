"""Bounded model-compatible batch construction."""
def batch(requests,max_tokens,max_requests,now):
    if any(type(v) is not int or v<=0 for v in (max_tokens,max_requests)):raise ValueError("invalid limits")
    eligible=[r for r in requests if r["deadline"]>now and type(r["tokens"]) is int and 0<r["tokens"]<=max_tokens]
    eligible.sort(key=lambda r:(-r["priority"],r["deadline"],r["id"]))
    if not eligible:return []
    first=eligible[0];out=[];total=0
    for r in eligible:
        if (r["model"],r["tenant"])!=(first["model"],first["tenant"]):continue
        if len(out)>=max_requests:break
        if total+r["tokens"]<=max_tokens:out.append(r["id"]);total+=r["tokens"]
    return out
