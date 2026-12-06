"""Advisory GPU time-share admission in integer millicores."""
def admit(allocations,requested,capacity=1000):
    if any(type(v) is not int or v<0 for v in [*allocations,requested,capacity]) or requested==0:raise ValueError("invalid share")
    return sum(allocations)+requested<=capacity
