"""Deterministic bounded transfer chunk planning."""
def chunks(size,limit=16777216,alignment=4096):
    if any(type(x) is not int for x in (size,limit,alignment)) or not 0<=size<=1099511627776 or not 1<=alignment<=limit<=268435456:raise ValueError("invalid bounds")
    step=limit//alignment*alignment
    if (size+step-1)//step>65536:raise ValueError("too many chunks")
    return [(offset,min(step,size-offset)) for offset in range(0,size,step)]
