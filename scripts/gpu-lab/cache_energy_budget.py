"""Advisory energy and carbon estimation."""
import math
def estimate(watts,seconds,carbon_intensity,price):
    if any(not math.isfinite(v) or v<0 for v in (watts,seconds,carbon_intensity,price)):raise ValueError("invalid estimate")
    kwh=watts*seconds/3600000
    return {"kwh":kwh,"carbon_grams":kwh*carbon_intensity,"cost":kwh*price}
def rank(devices,seconds,budget):
    if not math.isfinite(budget) or budget<0:raise ValueError("invalid budget")
    rows=[]
    for d in devices:
        if d.get("healthy") is not True:continue
        e=estimate(d["watts"],seconds,d["carbon_intensity"],d["price"])
        if e["kwh"]<=budget:rows.append((e["carbon_grams"],e["cost"],d["id"]))
    return [r[2] for r in sorted(rows)]
