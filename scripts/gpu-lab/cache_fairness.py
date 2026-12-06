"""Weighted dominant-resource fairness ranking."""
def rank(tenants,capacity):
    if not capacity or any(v<=0 for v in capacity.values()):raise ValueError("invalid capacity")
    rows=[]
    for t in tenants:
        weight=t["weight"]
        if weight<=0 or any(v<0 for v in t["used"].values()):raise ValueError("invalid usage")
        share=max(t["used"].get(k,0)/v for k,v in capacity.items())
        rows.append((share/weight,t["id"]))
    return [r[1] for r in sorted(rows)]
