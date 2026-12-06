"""Offline accelerator placement planner; does not reserve or schedule devices."""
import itertools
import math

def number(value):
    return isinstance(value, (int,float)) and not isinstance(value,bool) and math.isfinite(value) and value >= 0

def plan(devices, count, memory_mib, power_budget_w, max_temperature=85):
    if not isinstance(count,int) or isinstance(count,bool) or not 1 <= count <= 8:
        raise ValueError("count must be 1..8")
    if not all(number(v) for v in (memory_mib,power_budget_w,max_temperature)):
        raise ValueError("invalid resource constraint")
    if len(devices)>64:
        raise ValueError("planner supports at most 64 devices")
    seen=set()
    groups={}
    for d in devices:
        uuid=d["uuid"]
        if not isinstance(uuid,str) or not uuid or uuid in seen:
            raise ValueError("invalid or duplicate device")
        seen.add(uuid)
        if d.get("available") is not True:
            continue
        if not all(number(d.get(k)) for k in ("free_memory_mib","power_limit_w","temperature_c")):
            continue
        if d["power_limit_w"]<=0 or d["free_memory_mib"]<memory_mib or d["temperature_c"]>max_temperature:
            continue
        node=d.get("node")
        if not isinstance(node,str) or not node:
            continue
        groups.setdefault(node,[]).append(d)
    # Additive power objective: the cheapest count on each node is optimal.
    candidates=[]
    for node,items in groups.items():
        selected=sorted(items,key=lambda d:(d["power_limit_w"],d["temperature_c"],d["uuid"]))[:count]
        if len(selected)!=count:
            continue
        power=sum(d["power_limit_w"] for d in selected)
        if power>power_budget_w:
            continue
        ids=sorted(d["uuid"] for d in selected)
        candidates.append((power,sum(d["temperature_c"] for d in selected),node,ids))
    if not candidates:
        return {"feasible":False,"reason":"no eligible single-node allocation within constraints","reserved":False}
    power,_,node,ids=min(candidates)
    return {"feasible":True,"node":node,"devices":ids,"gpu_power_limit_w":power,"reserved":False}

def energy_kwh(samples,max_gap_seconds=60):
    """Trapezoidal integration of timestamped watts; reject missing intervals."""
    if not number(max_gap_seconds) or max_gap_seconds==0 or len(samples)<2:
        raise ValueError("invalid sampling interval")
    total=0.0
    for (t0,p0),(t1,p1) in zip(samples,samples[1:]):
        if not all(number(v) for v in (t0,p0,t1,p1)) or not 0<t1-t0<=max_gap_seconds:
            raise ValueError("invalid or missing telemetry interval")
        total+=(p0+p1)/2*(t1-t0)
    return total/3600000
