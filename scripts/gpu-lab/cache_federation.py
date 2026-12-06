"""Advisory multi-cluster placement with freshness and capacity gates."""
import math
def rank(clusters,*,model,gpus,memory,now,max_age=30,regions=None):
    if type(gpus) is not int or type(memory) is not int or min(gpus,memory)<0 or not math.isfinite(now) or not 0<max_age<=3600:raise ValueError("invalid request")
    eligible=[]
    for c in clusters:
        try:
            age=now-c["timestamp"];cost=c["cost"];latency=c["latency_ms"]
            if not all(math.isfinite(x) for x in (age,cost,latency)) or min(cost,latency)<0:continue
            if not 0<=age<=max_age or c["healthy"] is not True or model not in c["models"]:continue
            if regions is not None and c["region"] not in regions:continue
            if c["free_gpus"]<gpus or c["free_memory"]<memory:continue
            eligible.append((cost,latency,c["id"]))
        except (KeyError,TypeError,ValueError):continue
    return [x[2] for x in sorted(eligible)]
