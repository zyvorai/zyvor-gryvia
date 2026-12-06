"""Bounded sequential prefetch with per-item outcomes."""
def prefetch(runtime,requests,health,now,*,max_entries=16,max_bytes=128*1024*1024):
    from cache_tensor import validate
    if not 1<=max_entries<=1024 or not 1<=max_bytes<=512*1024*1024:raise ValueError("invalid limits")
    results=[]; reserved=0
    for identity,shape in requests:
        if len(results)>=max_entries:break
        size=validate(identity["dtype"],shape)
        if reserved+size>max_bytes:break
        reserved+=size
        try:
            data=runtime.get(identity,health,now,shape)
            results.append({"state":"hit" if data is not None else "miss","data":data})
        except (OSError,ValueError):
            results.append({"state":"error","data":None})
    return results
