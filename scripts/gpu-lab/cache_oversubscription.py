"""Advisory memory admission; no GPU memory isolation is implied."""
def admit(physical,reserved,requested,*,ratio=1.0,pressure=False):
    if any(type(v) is not int or v<0 for v in (physical,reserved,requested)) or not 1<=ratio<=2:raise ValueError("invalid budget")
    ceiling=physical if pressure else int(physical*ratio)
    return reserved+requested<=ceiling
