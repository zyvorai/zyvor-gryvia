"""Vendor-neutral inventory placement."""
def select(devices,vendors,memory,features=()):
    if type(memory) is not int or memory<0:raise ValueError("invalid memory")
    return sorted(d["id"] for d in devices if d.get("healthy") is True and d["vendor"] in vendors and d["free_memory"]>=memory and set(features)<=set(d.get("features",())))
