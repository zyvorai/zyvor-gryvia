"""Advisory ranking of cache peers using caller-supplied GPU locality."""
import math

def rank(peers, *, node, numa, fabric):
    def score(p):
        latency=p.get("latency_ms",1000)
        if not isinstance(latency,(int,float)) or not math.isfinite(latency) or latency<0:latency=1000
        local=p.get("node")==node and node is not None
        same_numa=local and numa is not None and p.get("numa")==numa
        same_fabric=fabric is not None and p.get("fabric")==fabric
        return (not same_numa,not local,not same_fabric,latency,p["origin"])
    return sorted((p for p in peers if p.get("healthy") is True),key=score)
