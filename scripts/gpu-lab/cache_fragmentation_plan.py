"""Estimate contiguous allocation feasibility from allocator-provided extents."""
def assess(extents,requested):
    if type(requested) is not int or requested<=0 or any(type(x) is not int or x<0 for x in extents):raise ValueError("invalid extent")
    total=sum(extents);largest=max(extents,default=0)
    return {"free":total,"largest":largest,"fragmented":total>=requested>largest,"fits":largest>=requested,"fragmentation_ratio":1-largest/total if total else 0}
