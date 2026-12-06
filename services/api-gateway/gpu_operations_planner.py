# Copyright 2026 Zyvor AI Labs
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0
"""Offline GPU operations planners. No privileged mutations or hardware claims."""
import math
from decimal import Decimal

def number(x, name, minimum=0):
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or x < minimum:
        raise ValueError(name)
    return x

def inventory(nodes):
    """Normalize actual Kubernetes allocatable resources without guessing free capacity."""
    vendors = {"nvidia.com/gpu": "nvidia", "amd.com/gpu": "amd",
               "gpu.intel.com/i915": "intel", "gpu.intel.com/xe": "intel",
               "habana.ai/gaudi": "habana", "aws.amazon.com/neuron": "aws"}
    out = []
    for n in nodes:
        for key, value in n.get("status", {}).get("allocatable", {}).items():
            vendor = vendors.get(key) or ("nvidia" if key.startswith("nvidia.com/mig-") else None)
            if vendor:
                if not str(value).isdigit():
                    raise ValueError("noninteger accelerator capacity")
                out.append({"node": n["metadata"]["name"], "resource": key,
                            "vendor": vendor, "allocatable": int(value), "free": None})
    return out

def doctor(sample):
    """Classify supplied telemetry; missing data is never healthy."""
    required = ("temperature_c", "ecc_uncorrected", "xid", "driver_ok")
    if any(k not in sample or sample[k] is None for k in required):
        return {"state": "unknown", "action": "collect-telemetry"}
    temp = number(sample["temperature_c"], "temperature", -100)
    ecc = number(sample["ecc_uncorrected"], "ecc")
    xid = number(sample["xid"], "xid")
    if sample["driver_ok"] is not True or ecc or xid:
        return {"state": "critical", "action": "review-quarantine"}
    if temp >= number(sample.get("thermal_limit_c", 85), "thermal limit", 1):
        return {"state": "warning", "action": "review-cooling"}
    return {"state": "healthy-observation", "action": "none"}

def placement(devices, memory_mib, milli_gpu, vendor=None):
    """Conservative single-device recommendation, not an allocation or isolation mechanism."""
    number(memory_mib, "memory", 1)
    number(milli_gpu, "milli_gpu", 1)
    if milli_gpu > 1000:
        raise ValueError("single-device request exceeds capacity")
    eligible = []
    for d in devices:
        if d.get("healthy") is not True or (vendor and d.get("vendor") != vendor):
            continue
        if milli_gpu < 1000 and d.get("isolation_verified") is not True:
            continue
        if number(d["free_mib"], "free memory") >= memory_mib and number(d["free_milli"], "free share") >= milli_gpu:
            eligible.append(d)
    return min(eligible, key=lambda d: (d["free_mib"]-memory_mib, d["id"]))["id"] if eligible else None

def route(workers, prefix_digest, tenant):
    """Route only among tenant-authorized healthy decode workers."""
    choices = [w for w in workers if w.get("healthy") is True and w.get("tenant") == tenant
               and w.get("role") == "decode"]
    for w in choices:
        number(w["queued_tokens"], "queued tokens")
    return min(choices, key=lambda w: (prefix_digest not in w.get("prefixes", []),
                                       w["queued_tokens"], w["id"]))["id"] if choices else None

def energy(samples, max_gap=60):
    """Trapezoidal integration of measured watts; reject gaps and unordered timestamps."""
    if len(samples) < 2:
        raise ValueError("insufficient samples")
    number(max_gap, "max gap", 1)
    joules = 0.0
    for (t0,w0),(t1,w1) in zip(samples, samples[1:]):
        number(t0,"timestamp"); number(t1,"timestamp")
        number(w0,"watts"); number(w1,"watts")
        if not 0 < t1-t0 <= max_gap:
            raise ValueError("invalid telemetry interval")
        joules += (w0+w1)/2*(t1-t0)
    return {"joules": joules, "kwh": joules/3600000}

def quote(seconds, devices, hourly_rate):
    """Exact decimal estimate; no invoice or payment side effect."""
    number(seconds,"seconds"); number(devices,"devices",1)
    if not isinstance(devices,int):
        raise ValueError("whole devices required")
    rate = Decimal(str(hourly_rate))
    if not rate.is_finite() or rate < 0:
        raise ValueError("invalid rate")
    return str((Decimal(str(seconds))*devices*rate/3600).quantize(Decimal("0.000001")))

def recovery(checkpoints, expected_digest):
    """Pick latest explicitly verified compatible checkpoint."""
    valid = [c for c in checkpoints if c.get("verified") is True and c.get("digest") == expected_digest]
    for c in valid:
        number(c["step"],"step")
    return max(valid,key=lambda c:(c["step"],c["id"]))["id"] if valid else None

def attestation(evidence, expected_nonce):
    """Gate on externally verified evidence; never performs cryptographic verification."""
    return bool(expected_nonce and evidence.get("nonce") == expected_nonce
                and evidence.get("signature_verified") is True
                and evidence.get("measurement_allowed") is True
                and evidence.get("fresh") is True)

def fabric(links, min_ratio=0.8):
    number(min_ratio,"ratio",0)
    if min_ratio > 1:
        raise ValueError("ratio exceeds one")
    out = []
    for l in links:
        expected=number(l["expected_gbps"],"expected",0.001)
        observed=number(l["observed_gbps"],"observed")
        out.append({"id":l["id"],"ratio":observed/expected,
                    "qualified": observed/expected >= min_ratio and l.get("fresh") is True
                    and l.get("errors")==0})
    return out

def simulate(devices, jobs):
    """Static packing simulation with no preemption or live execution."""
    pool=[dict(d) for d in devices]
    result=[]
    for j in jobs:
        chosen=placement(pool,j["memory_mib"],j["milli_gpu"],j.get("vendor"))
        result.append({"job":j["id"],"device":chosen})
        if chosen is not None:
            d=next(d for d in pool if d["id"]==chosen)
            d["free_mib"]-=j["memory_mib"]
            d["free_milli"]-=j["milli_gpu"]
    return result
