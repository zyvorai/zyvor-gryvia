# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0
"""Bounded GPU fleet analytics; no scheduling, eviction, or node mutations."""
from collections import defaultdict
from datetime import datetime, timezone
import json
import math
from statistics import median

RESOURCE = "nvidia.com/gpu"
OBSERVATION = "gryvia.io/gpu-fleet-observation"


def integer(value, name, lo=0, hi=10**9):
    if type(value) is not int or not lo <= value <= hi:
        raise ValueError(name)
    return value


def number(value, name, lo=0, hi=10**12):
    if type(value) not in (int, float) or not math.isfinite(value) or not lo <= value <= hi:
        raise ValueError(name)
    return value


def text(value):
    if not isinstance(value, str) or not value or len(value) > 253:
        raise ValueError("identifier")
    return value


def records(items, limit=256):
    if not isinstance(items, list) or len(items) > limit or any(not isinstance(i, dict) for i in items):
        raise ValueError("invalid records")
    return items


def quantity(raw):
    if type(raw) is int:
        return integer(raw, "device quantity", hi=10**6)
    if not isinstance(raw, str) or len(raw) > 8 or not raw.isascii() or not raw.isdigit():
        raise ValueError("nonintegral device quantity")
    return integer(int(raw), "device quantity", hi=10**6)


def observation(raw, capacity, labels, allocatable, now):
    """Same conservative scope/freshness checks as the fleet scheduler."""
    if not isinstance(raw, str) or not raw or len(raw) > 4096:
        return None
    if labels.get("gryvia.io/gpu-sharing", "") not in ("", "none"):
        return None
    if labels.get("nvidia.com/gpu.replicas", "") not in ("", "1"):
        return None
    if labels.get("nvidia.com/mig.strategy", "") not in ("", "none"):
        return None
    if any(k.startswith("nvidia.com/mig-") for k in allocatable):
        return None
    try:
        o = json.loads(raw)
        if not isinstance(o, dict) or o["resource"] != RESOURCE:
            return None
        ts = datetime.fromisoformat(o["observedAt"].replace("Z", "+00:00"))
        age = (now - ts).total_seconds()
        if not 0 <= age <= 120 or integer(o["devices"], "devices", 1, 1024) != capacity:
            return None
        integer(o["minFreeMiB"], "memory", hi=1 << 22)
        integer(o["maxTemperatureC"], "temperature", 1, 150)
        power = integer(o["maxPowerW"], "peak watts", hi=3000)
        integer(o["totalPowerW"], "total watts", power, power * capacity)
        degraded = integer(o["degradedDevices"], "degraded", hi=capacity)
        integer(o["failedDevices"], "failed", hi=capacity - degraded)
        return {k: o[k] for k in ("observedAt", "devices", "minFreeMiB", "maxTemperatureC",
                                   "maxPowerW", "totalPowerW", "degradedDevices", "failedDevices")}
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return None


def pod_gpu_request(pod):
    """Effective pod request: app + restartable init sidecars, init peak, overhead."""
    spec = pod.get("spec") or {}

    def req(container):
        resources = container.get("resources") or {}
        return quantity((resources.get("requests") or {}).get(
            RESOURCE, (resources.get("limits") or {}).get(RESOURCE, 0)))

    app = sum(req(c) for c in spec.get("containers") or [])
    sidecars = peak = 0
    for c in spec.get("initContainers") or []:
        count = req(c)
        if c.get("restartPolicy") == "Always":
            sidecars += count
            peak = max(peak, sidecars)
        else:
            peak = max(peak, sidecars + count)
    return max(app + sidecars, peak) + quantity((spec.get("overhead") or {}).get(RESOURCE, 0))


def live_fleet(nodes, pods, now=None):
    """Best-effort Kubernetes API snapshot; bound requests, not device assignments."""
    now = now or datetime.now(timezone.utc)
    usage = defaultdict(int)
    seen_pods = set()
    for p in records(pods, 8000):
        uid = text(p["metadata"]["uid"])
        if uid in seen_pods:
            raise ValueError("duplicate pod")
        seen_pods.add(uid)
        spec, status = p.get("spec") or {}, p.get("status") or {}
        if status.get("phase") in ("Succeeded", "Failed") or not spec.get("nodeName"):
            continue
        # Deleting and bound Pending pods still own capacity until released.
        usage[spec["nodeName"]] += pod_gpu_request(p)
    result, seen_nodes = [], set()
    for n in records(nodes, 8000):
        meta, spec, status = n["metadata"], n.get("spec") or {}, n.get("status") or {}
        name = text(meta["name"])
        if name in seen_nodes:
            raise ValueError("duplicate node")
        seen_nodes.add(name)
        alloc = status.get("allocatable") or {}
        if RESOURCE not in alloc:
            continue
        capacity = quantity(alloc[RESOURCE])
        ready = any(c.get("type") == "Ready" and c.get("status") == "True" for c in status.get("conditions") or [])
        schedulable = ready and not spec.get("unschedulable")
        obs = observation((meta.get("annotations") or {}).get(OBSERVATION), capacity,
                          meta.get("labels") or {}, alloc, now)
        used = usage[name]
        result.append({"node": name, "resource": RESOURCE, "allocatable": capacity,
                       "boundRequests": used, "unrequested": max(0, capacity-used),
                       "overrequested": max(0, used-capacity), "readyAndUncordoned": schedulable,
                       "observation": obs, "health": ("unknown" if obs is None else
                           "failed-thermal" if obs["failedDevices"] else
                           "degraded-thermal" if obs["degradedDevices"] else "normal-thermal")})
    return {"nodes": sorted(result, key=lambda n: n["node"]),
            "allocatable": sum(n["allocatable"] for n in result),
            "boundRequests": sum(n["boundRequests"] for n in result),
            "readyUncordonedUnrequested": sum(n["unrequested"] for n in result if n["readyAndUncordoned"]),
            "observedNodes": sum(n["observation"] is not None for n in result),
            "snapshotAt": now.isoformat(),
            "limitations": ["non-atomic node and pod listings", "excludes scheduler holds, DRA and MIG",
                            "taints, affinity, sharing and device allocation may change feasibility"]}


def timeline(samples, fields, max_gap):
    samples = records(samples)
    if len(samples) < 3:
        raise ValueError("at least three samples")
    number(max_gap, "maximum gap", 1, 86400)
    timestamps = [number(s["timestamp"], "timestamp") for s in samples]
    if any(not 1 <= b-a <= max_gap for a, b in zip(timestamps, timestamps[1:])):
        raise ValueError("unordered samples or excessive gap")
    values = [[validate(s[k]) for s in samples] for k, validate in fields]
    return timestamps, values


def slope(t, values):
    # Theil-Sen median of pairwise slopes is robust to isolated spikes.
    return median((values[j]-values[i])/(t[j]-t[i])
                  for i in range(len(t)) for j in range(i+1, len(t)))


def risk(samples, horizon_seconds=900, thermal_limit_c=85, max_gap=120):
    """Trend/threshold evidence for one device and boot epoch, not a failure probability."""
    number(horizon_seconds, "horizon", 1, 86400)
    number(thermal_limit_c, "temperature limit", 1, 150)
    t, (temp, ecc, xid) = timeline(samples, [
        ("temperature_c", lambda v: number(v, "temperature", 1, 150)),
        ("ecc_uncorrected_total", lambda v: integer(v, "ECC counter", hi=10**12)),
        ("xid_events_total", lambda v: integer(v, "XID counter", hi=10**12))], max_gap)
    if any(b < a for series in (ecc, xid) for a, b in zip(series, series[1:])):
        raise ValueError("counter reset: split history by boot epoch")
    heat_slope = slope(t, temp)
    # Require at least three positive consecutive readings before projecting heat.
    rising = temp[-3] < temp[-2] < temp[-1] and heat_slope > 0
    seconds = (thermal_limit_c-temp[-1])/heat_slope if rising and temp[-1] < thermal_limit_c else None
    signals = []
    if ecc[-1] > ecc[0]: signals.append("uncorrected-ecc-increased")
    if xid[-1] > xid[0]: signals.append("xid-events-increased")
    if temp[-1] >= thermal_limit_c: signals.append("thermal-threshold-exceeded")
    if seconds is not None and seconds <= horizon_seconds: signals.append("thermal-threshold-trending")
    critical = any(s in signals for s in ("uncorrected-ecc-increased", "xid-events-increased", "thermal-threshold-exceeded"))
    return {"state": "critical-evidence" if critical else "watch" if signals else "no-evidence-in-window",
            "signals": signals, "samples": len(t), "windowSeconds": t[-1]-t[0],
            "temperatureSlopeCPerMinute": round(heat_slope*60, 4),
            "secondsToThermalThreshold": round(seconds, 1) if seconds is not None and seconds <= horizon_seconds else None,
            "action": "review-quarantine-and-checkpoints" if critical else "review-cooling" if signals else "continue-observing",
            "failureProbability": None}


def forecast(samples, capacity, horizon_seconds=3600, reserve=0, max_gap=900):
    """Single resource/pool demand scenario, including explicitly supplied queued demand."""
    integer(capacity, "capacity", hi=10**6)
    integer(reserve, "reserve", hi=10**6)
    number(horizon_seconds, "horizon", 1, 86400*7)
    t, (allocated, queued) = timeline(samples, [
        ("allocated", lambda v: integer(v, "allocated", hi=10**6)),
        ("queued", lambda v: integer(v, "queued", hi=10**6))], max_gap)
    demand = [a+q for a, q in zip(allocated, queued)]
    rate = slope(t, demand)
    projected = max(demand[-1], max(demand), math.ceil(demand[-1]+max(0, rate)*horizon_seconds))
    target = projected+reserve
    return {"currentDemand": demand[-1], "observedPeak": max(demand), "projectedDemand": projected,
            "reserve": reserve, "targetCapacity": target, "additionalCapacity": max(0, target-capacity),
            "headroomNow": capacity-demand[-1], "trendDevicesPerHour": round(rate*3600, 3),
            "sampleCount": len(t), "horizonSeconds": horizon_seconds, "method": "peak-or-positive-median-slope",
            "confidenceInterval": None}


def rebalance(nodes, workloads, now, checkpoint_max_age=900, reserve_per_node=0, max_sources=8):
    """Plan complete, checkpoint-gated source evacuation without claiming admission.

    Caller must attest destination eligibility, disruption permission and complete
    source inventory. One plan consumes destination device and power headroom once.
    """
    number(now, "now")
    integer(checkpoint_max_age, "checkpoint max age", 1, 86400)
    integer(reserve_per_node, "reserve per node", hi=1024)
    integer(max_sources, "max sources", 1, 32)
    by_node = {}
    for n in records(nodes):
        name = text(n["id"])
        if name in by_node:
            raise ValueError("duplicate node")
        capacity = integer(n["capacity"], "capacity", 1, 1024)
        used = integer(n["used"], "used", 0, capacity)
        current = number(n["power_w"], "power", hi=3_072_000)
        limit = number(n["power_limit_w"], "power limit", 1, 3_072_000)
        state = n["state"]
        if state not in ("healthy", "at-risk", "unknown"):
            raise ValueError("node state")
        by_node[name] = dict(n, id=name, pool=text(n["pool"]), capacity=capacity,
                             used=used, power_w=current, power_limit_w=limit, state=state)
    by_source = defaultdict(list)
    seen = set()
    for w in records(workloads):
        uid, source = text(w["uid"]), text(w["node"])
        if uid in seen or source not in by_node:
            raise ValueError("duplicate workload or unknown source")
        seen.add(uid)
        count = integer(w["gpus"], "GPU count", 1, 1024)
        draw = number(w["estimated_incremental_w"], "incremental watts", 0, 3_072_000)
        allowed = w["allowed_nodes"]
        if not isinstance(allowed, list) or len(allowed) > 256:
            raise ValueError("allowed destinations")
        allowed = frozenset(text(a) for a in allowed)
        if not allowed <= by_node.keys():
            raise ValueError("unknown destination")
        by_source[source].append(dict(w, uid=uid, gpus=count, estimated_incremental_w=draw, allowed_nodes=allowed))

    def checkpoint_ok(w):
        c = w.get("checkpoint")
        if not isinstance(c, dict) or c.get("verified") is not True or c.get("workload_uid") != w["uid"]:
            return False
        try:
            digest = c["sha256"]
            age = now-number(c["created_at"], "checkpoint timestamp")
            return (isinstance(digest, str) and len(digest) == 64
                    and all(ch in "0123456789abcdef" for ch in digest)
                    and 0 <= age <= checkpoint_max_age)
        except (ValueError, KeyError, TypeError):
            return False

    used = {n: v["used"] for n, v in by_node.items()}
    power = {n: v["power_w"] for n, v in by_node.items()}
    evacuated, receiving = set(), set()
    plans, blocked = [], []
    candidates = sorted(by_node.values(), key=lambda n: (n["state"] != "at-risk", n["used"]/n["capacity"], n["id"]))
    for n in candidates:
        src = n["id"]
        if len(plans) >= max_sources:
            break
        if n["state"] == "unknown" or n.get("drain_allowed") is not True or src in receiving:
            continue
        ws = by_source[src]
        if n.get("inventory_complete") is not True or sum(w["gpus"] for w in ws) != used[src]:
            blocked.append({"node": src, "reason": "incomplete source inventory"})
            continue
        if any(w.get("disruption_allowed") is not True or not checkpoint_ok(w) for w in ws):
            blocked.append({"node": src, "reason": "checkpoint or disruption permission missing"})
            continue
        # Plan transactionally: any failed move discards all source moves.
        next_used, next_power, moves = dict(used), dict(power), []
        for w in sorted(ws, key=lambda w: (-w["gpus"], w["uid"])):
            dest = [d for d in by_node.values() if d["id"] != src and d["id"] not in evacuated
                    and d["id"] in w["allowed_nodes"] and d["state"] == "healthy"
                    and d["pool"] == n["pool"] and d.get("destination_allowed") is True
                    and d["capacity"]-next_used[d["id"]]-reserve_per_node >= w["gpus"]
                    and next_power[d["id"]]+w["estimated_incremental_w"] <= d["power_limit_w"]]
            if not dest:
                break
            # Best-fit destination keeps more whole nodes available for evacuation.
            dest_id = min(dest, key=lambda d: (d["capacity"]-next_used[d["id"]]-w["gpus"],
                                              next_power[d["id"]], d["id"]))["id"]
            next_used[dest_id] += w["gpus"]
            next_power[dest_id] += w["estimated_incremental_w"]
            moves.append({"workloadUID": w["uid"], "destination": dest_id, "gpus": w["gpus"],
                          "checkpointSHA256": w["checkpoint"]["sha256"]})
        if len(moves) != len(ws):
            blocked.append({"node": src, "reason": "no complete compatible destination plan"})
            continue
        projected_delta = sum(w["estimated_incremental_w"] for w in ws)-power[src]
        if n["state"] != "at-risk" and projected_delta >= 0:
            blocked.append({"node": src, "reason": "no estimated GPU draw reduction if source powers off"})
            continue
        next_used[src] = 0
        # A source being emptied is not actually powered down. Retain current draw.
        used, power = next_used, next_power
        evacuated.add(src)
        receiving.update(m["destination"] for m in moves)
        plans.append({"source": src, "purpose": "risk-evacuation" if n["state"] == "at-risk" else "consolidation",
                      "moves": moves, "estimatedGpuDrawDeltaIfSourcePoweredOffW": projected_delta,
                      "requiresRevalidation": True})
    return {"plans": plans, "blocked": blocked,
            "destinationHeadroom": {k: max(0, by_node[k]["capacity"]-used[k]-reserve_per_node)
                                    for k in sorted(by_node) if k not in evacuated},
            "mode": "dry-run", "requires": ["revalidate checkpoint integrity and ownership",
                "revalidate PDBs, gang membership, affinity, topology, reservations and devices",
                "reserve target capacity before disruption", "explicit operator approval"],
            "powerBasis": "caller estimates; conditional on source power-off, not a measured saving"}
