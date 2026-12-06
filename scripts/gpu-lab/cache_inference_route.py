"""Model-aware routing with freshness, capacity and cache affinity."""
def rank(workers,model,tokens,now,max_age=30):
    if type(tokens) is not int or tokens<=0 or max_age<=0:raise ValueError("invalid request")
    rows=[]
    for w in workers:
        if w.get("healthy") is not True or not 0<=now-w["timestamp"]<=max_age or model not in w["models"] or w["free_tokens"]<tokens:continue
        rows.append((model not in w.get("cached_models",()),w["queue"],w["latency_ms"],w["id"]))
    return [r[-1] for r in sorted(rows)]
