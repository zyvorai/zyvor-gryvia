"""Rank candidate training groups using measured pair bandwidth."""
import math,itertools
def select(devices,links,count):
    ids=sorted(set(devices))
    if type(count) is not int or not 1<=count<=len(ids) or len(ids)>20 or math.comb(len(ids),count)>100000:raise ValueError("invalid group size")
    best=None
    for group in itertools.combinations(ids,count):
        rates=[links.get(tuple(sorted(pair)),0) for pair in itertools.combinations(group,2)]
        if any(not math.isfinite(r) or r<=0 for r in rates):continue
        score=(-min(rates,default=0),-sum(rates),group)
        if best is None or score<best:best=score
    return list(best[2]) if best else []
