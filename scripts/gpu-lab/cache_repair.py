"""Caller-driven repair from known old replicas to current placement."""
import hashlib
from cache_failover import retrieve
from cache_replication import replicate

def repair(cluster, digest, old_peers, *, reader=None, sender=None):
    assigned=cluster.assigned(digest)
    sources=dict(old_peers)
    sources.update({p:cluster.peers[p] for p in assigned})
    if len(sources)>16:raise ValueError("too many repair sources")
    options={} if reader is None else {"reader":reader}
    data=retrieve(digest,list(sources.items()),**options)
    if data is None:
        return {"state":"source_missing","digest":digest}
    options={} if sender is None else {"send":sender}
    result=replicate(data,[(p,cluster.peers[p]) for p in assigned],len(assigned),**options)
    return {"state":"acknowledged" if result["quorum_met"] else "partial","digest":digest,"replication":result}

def prewarm(cluster, payloads, *, max_entries=32, max_bytes=128*1024*1024, sender=None):
    if type(max_entries) is not int or not 1<=max_entries<=1024 or type(max_bytes) is not int or not 1<=max_bytes<=256*1024*1024:
        raise ValueError("invalid batch limits")
    results=[]
    total=0
    for data in payloads:
        if len(results)>=max_entries:break
        if not isinstance(data,bytes) or not 0<len(data)<=64*1024*1024:
            raise ValueError("invalid payload")
        if total+len(data)>max_bytes:break
        total+=len(data)
        options={} if sender is None else {"send":sender}
        results.append(cluster.put(data,**options))
    return {"bytes_attempted":total,"results":results}
