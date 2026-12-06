"""Advisory carbon placement using supplied regional forecasts."""
import math

def rank(sites, *, now, deadline, duration_hours, gpu_count, gpu_watts, allowed_regions, max_age=900):
    def num(v):
        return type(v) in (int,float) and math.isfinite(v) and v>=0
    if not all(num(v) for v in (now,deadline,duration_hours,gpu_watts,max_age)) or duration_hours<=0 or gpu_watts<=0 or type(gpu_count) is not int or gpu_count<=0 or max_age<=0:
        raise ValueError("invalid workload")
    if deadline<now:
        raise ValueError("deadline elapsed")
    result=[]
    seen=set()
    for site in sites:
        name=site["id"]
        if not isinstance(name,str) or not name or name in seen:
            raise ValueError("invalid or duplicate site")
        seen.add(name)
        if site.get("region") not in allowed_regions:
            continue
        fields=("forecast_at","valid_until","start_at","grams_per_kwh","pue","available_gpus")
        if not all(num(site.get(k)) for k in fields) or site["pue"]<1 or type(site["available_gpus"]) is not int:
            continue
        start=max(now,site["start_at"])
        finish=start+duration_hours*3600
        if not now-max_age<=site["forecast_at"]<=now or finish>min(deadline,site["valid_until"]) or site["available_gpus"]<gpu_count:
            continue
        energy=gpu_count*gpu_watts*duration_hours*site["pue"]/1000
        carbon=energy*site["grams_per_kwh"]
        if not num(energy) or not num(carbon):
            continue
        result.append(dict(site=name,start_at=start,finish_at=finish,estimated_kwh=energy,estimated_co2e_grams=carbon,reserved=False))
    return sorted(result,key=lambda r:(r["estimated_co2e_grams"],r["finish_at"],r["site"]))
