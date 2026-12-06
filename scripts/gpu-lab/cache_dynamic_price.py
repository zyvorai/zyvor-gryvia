"""Bounded utilization-based price quote in minor units."""
def quote(base,used,total,ceiling):
    if any(type(v) is not int for v in (base,used,total,ceiling)) or not 0<=used<=total or total<=0 or not 0<=base<=ceiling:raise ValueError("invalid quote")
    return min(ceiling,base+(base*used*used)//(total*total))
