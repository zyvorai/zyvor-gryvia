"""Advisory replica recommendation from measured queue and latency."""
import math
def recommend(current,queue,p95,target,minimum,maximum):
    if any(type(x) is not int or x<0 for x in (current,queue,minimum,maximum)) or minimum>maximum or not math.isfinite(p95) or not math.isfinite(target) or p95<0 or target<=0:raise ValueError("invalid SLO")
    desired=current
    if queue and p95>target:desired=max(1,current+1)
    elif not queue and p95<target*.5:desired=current-1
    return min(maximum,max(minimum,desired))
