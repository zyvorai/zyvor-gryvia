# Copyright 2027 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

"""Cost before submit: what a job or workspace would cost, and the budget and quota headroom it would use.

The price is the catalog effective price (:func:`routers.pricing.price_for`) of the SKU the usage record
producer would pick; the billed GPU count follows the quota operator's rules (gpu-share, MIG profile and
the SKU's ``billingBasis``). A missing price is reported as ``no-price`` and a figure that cannot be read
as ``None``: neither is ever turned into 0. Nothing here reserves or enforces anything.
"""
import math
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from . import tenancy
from .common import GROUP, VERSION, Deps, run
from .pricing import SKU_PLURAL, price_for
from .tenancy import namespace_of
from .uiutil import namespaces, parse_ts

SHARE_ANNOTATION = "gryvia.io/gpu-share"
MEMORY_ANNOTATION = "gryvia.io/gpu-memory"
MIN_BILLED_GPUS = 0.001
_MIG_MEMORY = re.compile(r"(\d+(?:\.\d+)?)\s*g(?:b)?\s*$", re.IGNORECASE)
_DURATION = re.compile(r"(\d+(?:\.\d+)?)(ns|us|ms|s|m|h)")
_UNIT_SECONDS = {"ns": 1e-9, "us": 1e-6, "ms": 1e-3, "s": 1, "m": 60, "h": 3600}


def timeout_seconds(raw: Any) -> Optional[int]:
    """``spec.timeout`` (``90m``, ``24h``, ``7d``, ``1d12h``) in seconds; None when empty or not a duration."""
    text = raw.strip() if isinstance(raw, str) else ""
    total, days = 0.0, text.find("d")
    if days > 0:
        if not text[:days].isdigit():
            return None
        total, text = int(text[:days]) * 86400.0, text[days + 1:]
    if text:
        parts = _DURATION.findall(text)
        if "".join(n + u for n, u in parts) != text:
            return None
        total += sum(float(n) * _UNIT_SECONDS[u] for n, u in parts)
    return int(total) if total >= 1 else None


def _int(v: Any) -> int:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else 0


def _number(v: Any) -> Optional[float]:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def _round(v: float) -> float:
    return round(v + 0.0, 3)


def total_gpus(spec: Dict[str, Any]) -> int:
    """Mirrors GryviaAIJobSpec.TotalGPUs: distributed jobs hold nodes x gpusPerNode."""
    dist = spec.get("distributed") or {}
    gpus = _int(spec.get("gpus"))
    if dist.get("enabled"):
        per = _int(dist.get("gpusPerNode"))
        if per <= 0:
            if gpus == 0:
                return 0
            per = 1
        return max(1, _int(dist.get("nodes"))) * per
    return 1 if gpus < 0 else gpus


def _share(annotations: Dict[str, str]) -> Optional[float]:
    try:
        v = float(str(annotations.get(SHARE_ANNOTATION, "")).strip())
    except ValueError:
        return None
    return v if math.isfinite(v) and v > 0 else None


def _mig_fraction(profile: str, gpu_type: str) -> float:
    m = _MIG_MEMORY.search(profile.strip())
    if not m or float(m.group(1)) <= 0:
        return 0.0
    slice_gb, device, gt = float(m.group(1)), 80.0, gpu_type.upper()
    for needle, size in (("40", 40), ("48", 48), ("24", 24), ("16", 16), ("80", 80), ("141", 141), ("H200", 141)):
        if needle in gt:
            device = float(size)
            break
    return 1.0 if slice_gb >= device else slice_gb / device


def effective_gpus(spec: Dict[str, Any], annotations: Dict[str, str]) -> float:
    """The compute share billed (GryviaAIJobSpec.EffectiveGPUs)."""
    whole = float(max(0, total_gpus(spec)))
    share = _share(annotations)
    if share is not None:
        return _round(whole * share if share <= 1 else share)
    mig = spec.get("migProfile") or ""
    if mig and whole > 0:
        frac = _mig_fraction(str(mig), str(spec.get("gpuType") or ""))
        if 0 < frac < 1:
            return _round(whole * frac)
    return whole


def _vram_gpus(spec: Dict[str, Any], annotations: Dict[str, str], memory_gib: float) -> float:
    whole = float(total_gpus(spec))
    share = _share(annotations)
    if share is not None:
        if share > 1:
            return share
        if share == 1:
            return whole
        mib = str(annotations.get(MEMORY_ANNOTATION, "")).strip()
        if mib.isdigit() and int(mib) > 0:
            return whole * min(1.0, int(mib) / (memory_gib * 1024))
        return whole * share
    m = _MIG_MEMORY.search(str(spec.get("migProfile") or "").strip())
    if m and float(m.group(1)) > 0:
        return whole * min(1.0, float(m.group(1)) / memory_gib)
    return whole


def bill(spec: Dict[str, Any], annotations: Dict[str, str], sku: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """GryviaAIJobSpec.Bill: billed GPUs, VRAM and the basis (compute share, vram or max)."""
    compute = effective_gpus(spec, annotations)
    out: Dict[str, Any] = {"gpus": total_gpus(spec), "billedGpus": compute, "basis": "share", "vramGiB": None}
    memory = _int(((sku or {}).get("spec") or {}).get("memoryGiB"))
    if memory <= 0 or total_gpus(spec) <= 0:
        return out
    vram = _vram_gpus(spec, annotations, float(memory))
    out["vramGiB"] = _round(vram * memory)
    basis = sku["spec"].get("billingBasis")
    if basis in ("vram", "max"):
        out["basis"] = basis
        out["billedGpus"] = max(_round(vram if basis == "vram" else max(compute, vram)), MIN_BILLED_GPUS)
    return out


def find_sku(skus: List[Dict[str, Any]], gpu_type: str, allowed: List[str]) -> Optional[Dict[str, Any]]:
    """The quota operator's spend.FindSKU: first enabled SKU by name for the type, within allowedSkus."""
    for sku in sorted(skus, key=lambda o: (o.get("metadata") or {}).get("name", "")):
        s = sku.get("spec") or {}
        if s.get("enabled", True) is False or str(s.get("gpuType") or "").lower() != gpu_type.lower():
            continue
        if allowed and (sku.get("metadata") or {}).get("name") not in allowed:
            continue
        return sku
    return None


def price_of(skus: Optional[List[Dict[str, Any]]], gpu_type: str, tenant: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """``status`` is priced, no-price (nothing configured) or unavailable (the catalog cannot be read)."""
    if skus is None:
        return {"status": "unavailable", "reason": "the GPU price catalog cannot be read"}
    if not gpu_type:
        return {"status": "no-price", "reason": "no GPU type selected"}
    tspec = (tenant or {}).get("spec") or {}
    sku = find_sku(skus, gpu_type, list(tspec.get("allowedSkus") or []))
    if sku is None:
        reason = f"no price is configured for GPU type {gpu_type}"
        if not skus:
            reason += " (the catalog is empty; usage records would use the built-in default rates)"
        return {"status": "no-price", "reason": reason}
    billing = tspec.get("billing") or {}
    price = price_for(sku.get("spec") or {}, billing.get("region") or "", billing.get("tier") or "")
    name = (sku.get("metadata") or {}).get("name", "")
    if not price["hourlyRate"] > 0:
        return {"status": "no-price", "sku": name, "reason": f"SKU {name} has no hourly rate"}
    return {"status": "priced", "sku": name, **price}


def _covers(budget: Dict[str, Any], ns: str, quotas: List[Dict[str, Any]]) -> bool:
    scope = (budget.get("spec") or {}).get("scope") or {}
    kind, name = str(scope.get("type") or "").lower(), str(scope.get("name") or "")
    if not name:
        return False
    if kind == "namespace":
        return name == ns
    if kind == "tenant":
        return ns == namespace_of(name)
    if kind == "team":
        return ns == namespace_of(name) or any(
            (q.get("spec") or {}).get("team") == name and ns in ((q.get("spec") or {}).get("namespaces") or [])
            for q in quotas)
    return False


def _active(budget: Dict[str, Any], now: datetime) -> bool:
    """False only for a custom period that is over or has not started."""
    period = (budget.get("spec") or {}).get("period") or {}
    if str(period.get("type") or "").lower() != "custom":
        return True
    start, end = parse_ts(period.get("startDate")), parse_ts(period.get("endDate"))
    if start and now < start:
        return False
    # a date-only end covers that whole day
    if end and (now - end).total_seconds() >= (86400 if len(str(period.get("endDate"))) == 10 else 0):
        return False
    return True


def _row(name: str, kind: str, period: str, limit: float, spent: Optional[float], unit: str,
         add: Optional[float], hard: bool) -> Dict[str, Any]:
    remaining = None if spent is None else round(limit - spent, 4)
    exceeds = None
    if remaining is not None:
        if remaining <= 0:
            exceeds = True
        elif add is not None:
            exceeds = add > remaining
    return {"name": name, "kind": kind, "period": period, "unit": unit, "limit": limit,
            "spent": None if spent is None else round(spent, 4), "remaining": remaining,
            "remainingAfter": None if remaining is None or add is None else round(remaining - add, 4),
            "exceeds": exceeds, "hard": hard}


def budget_rows(budgets: List[Dict[str, Any]], quotas: List[Dict[str, Any]], ns: str, cost_usd: Optional[float],
                gpu_hours: Optional[float], now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Spend limits covering ``ns``, with the spend the operator last reported (None when it has not)."""
    now = now or datetime.now(timezone.utc)
    rows: List[Dict[str, Any]] = []
    for q in quotas:
        spec = q.get("spec") or {}
        budget = spec.get("budget") or {}
        limit = _number(budget.get("monthlyBudget")) or 0
        if ns not in (spec.get("namespaces") or []) or limit <= 0:
            continue
        status = (q.get("status") or {}).get("budgetStatus")
        spent = (_number(status.get("spentThisMonth")) or 0.0) if isinstance(status, dict) else None
        rows.append(_row((q.get("metadata") or {}).get("name", ""), "GryviaQuota", "monthly", limit, spent, "USD",
                         cost_usd, bool(budget.get("hardLimit"))))
    for b in budgets:
        if not _covers(b, ns, quotas) or not _active(b, now):
            continue
        spec = b.get("spec") or {}
        limits, enf = spec.get("limits") or {}, spec.get("enforcement") or {}
        hard = bool(enf.get("enabled")) and str(enf.get("action") or "").lower() == "block"
        usage = (b.get("status") or {}).get("usage")
        name = (b.get("metadata") or {}).get("name", "")
        period = (spec.get("period") or {}).get("type") or "monthly"
        for key, unit, add in (("costUSD", "USD", cost_usd), ("gpuHours", "GPU-h", gpu_hours)):
            limit = _number(limits.get(key)) or 0
            if limit <= 0:
                continue
            spent = (_number(usage.get(key)) or 0.0) if isinstance(usage, dict) else None
            rows.append(_row(name, "GryviaBudget", period, limit, spent, unit, add, hard))
    return rows


def quota_rows(quotas: List[Dict[str, Any]], tenant: Optional[Dict[str, Any]], jobs: Dict[str, List[Dict[str, Any]]],
               ns: str, gpus: int) -> List[Dict[str, Any]]:
    """GPU quota headroom. ``jobs`` maps a namespace to its jobs; a namespace missing from it could not be
    read, which leaves ``inUseGpus`` unknown (not 0)."""
    def held(nss: List[str]) -> Optional[int]:
        if any(n not in jobs for n in nss):
            return None
        return sum(total_gpus(j.get("spec") or {}) for n in nss for j in jobs[n]
                   if (j.get("status") or {}).get("phase") in ("Running", "Scheduling"))

    def row(name: str, kind: str, limit: int, nss: List[str]) -> Dict[str, Any]:
        used = held(nss)
        headroom = None if used is None else max(0, limit - used)
        return {"name": name, "kind": kind, "limitGpus": limit, "inUseGpus": used, "headroomGpus": headroom,
                "exceeds": None if headroom is None else gpus > headroom}

    rows = []
    for q in quotas:
        spec = q.get("spec") or {}
        limit = _int((spec.get("gpuQuota") or {}).get("maxGPUs"))
        nss = spec.get("namespaces") or []
        if ns in nss and limit > 0:
            rows.append(row((q.get("metadata") or {}).get("name", ""), "GryviaQuota", limit, list(nss)))
    limit = _int((((tenant or {}).get("spec") or {}).get("quotas") or {}).get("concurrentGPUs"))
    if limit > 0:
        rows.append(row(tenancy.tenant_name(tenant), "GryviaTenant", limit, [ns]))
    return rows


async def _cluster(custom: Any, plural: str) -> Optional[List[Dict[str, Any]]]:
    """Cluster-scoped objects, or None when they cannot be read."""
    try:
        res = await run(custom.list_cluster_custom_object, group=GROUP, version=VERSION, plural=plural)
    except Exception:  # noqa: BLE001 - CRD missing / RBAC: report as unavailable
        return None
    return list(res.get("items", []))


async def estimate(custom: Any, ns: str, spec: Dict[str, Any], annotations: Optional[Dict[str, str]] = None,
                   kind: str = "job") -> Dict[str, Any]:
    """The estimate for one job or workspace in namespace ``ns``."""
    annotations = annotations or {}
    notes: List[str] = []
    skus = await _cluster(custom, SKU_PLURAL)
    try:
        tenant = next((t for t in await tenancy.list_tenants(custom)
                       if namespace_of(tenancy.tenant_name(t)) == ns), None)
    except HTTPException:
        tenant = None
        notes.append("The tenant directory cannot be read: tenant price and quota are not applied.")
    gpus = total_gpus(spec)
    gpu_type = str(spec.get("gpuType") or "")
    price = price_of(skus, gpu_type, tenant) if gpus > 0 else {"status": "no-price", "reason": "no GPUs requested"}
    sku = None
    if price.get("sku"):
        sku = next((s for s in skus or [] if (s.get("metadata") or {}).get("name") == price["sku"]), None)
    billing = bill(spec, annotations, sku)

    seconds = None
    if kind == "workspace":
        notes.append("A workspace has no timeout: the rate applies for as long as it runs.")
        notes.append("Workspaces are not written to usage records, so they do not count against budgets "
                     "or the GPU quota figures today.")
    elif spec.get("type") == "inference":
        notes.append("Inference jobs run until deleted; spec.timeout does not stop them, so there is no total.")
    else:
        seconds = timeout_seconds(spec.get("timeout"))
        if seconds is None:
            notes.append("No timeout set: the job has no upper bound, so there is no total.")

    priced = price["status"] == "priced"
    per_hour = round(billing["billedGpus"] * price["hourlyRate"], 4) if priced else None
    hours = None if seconds is None else seconds / 3600
    total = None if per_hour is None or hours is None else round(per_hour * hours, 4)
    gpu_hours = None if hours is None else round(billing["billedGpus"] * hours, 4)
    if total is not None:
        notes.append("Rate x billed GPUs x timeout, for one run. A job that finishes earlier costs less; "
                     "retries can cost more.")

    quotas = await _cluster(custom, "gryviaquotas")
    budgets = await _cluster(custom, "gryviabudgets")
    cost_usd = total if price.get("currency") == "USD" else None
    if total is not None and cost_usd is None:
        notes.append(f"Budget limits are in USD and the price is in {price['currency']}: headroom after this job "
                     "is not computed.")
    if kind == "workspace":  # not metered, so a workspace takes nothing from a budget
        cost_usd = gpu_hours = None
    rows = budget_rows(budgets or [], quotas or [], ns, cost_usd, gpu_hours)

    wanted = {ns}
    for q in quotas or []:
        nss = (q.get("spec") or {}).get("namespaces") or []
        if ns in nss:
            wanted.update(nss)
    jobs: Dict[str, List[Dict[str, Any]]] = {}
    for n in sorted(wanted):
        try:
            res = await run(custom.list_namespaced_custom_object, group=GROUP, version=VERSION, namespace=n,
                            plural="gryviaaijobs")
            jobs[n] = list(res.get("items", []))
        except Exception:  # noqa: BLE001 - leaves the in-use count unknown
            pass
    qrows = quota_rows(quotas or [], tenant, jobs, ns, gpus)

    return {
        "namespace": ns, "kind": kind, "price": price, "billing": billing, "timeoutSeconds": seconds,
        "perHour": per_hour, "total": total, "currency": price.get("currency"),
        "budgets": rows, "budgetsAvailable": budgets is not None and quotas is not None,
        "quotas": qrows, "quotasAvailable": quotas is not None, "notes": notes,
    }


class Distributed(BaseModel):
    model_config = ConfigDict(extra="ignore")

    enabled: bool = False
    nodes: int = Field(default=1, ge=0, le=4096)
    gpusPerNode: int = Field(default=0, ge=0, le=1024)


class Spec(BaseModel):
    model_config = ConfigDict(extra="ignore")  # a whole job spec may be sent; only these matter

    gpus: int = Field(default=0, ge=0, le=1048576)
    gpuType: str = Field(default="", max_length=63)
    timeout: str = Field(default="", max_length=32)
    type: str = Field(default="", max_length=32)
    migProfile: str = Field(default="", max_length=32)
    distributed: Optional[Distributed] = None


class EstimateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str = Field(default="job", pattern="^(job|workspace)$")
    spec: Spec
    annotations: Dict[str, str] = Field(default_factory=dict, max_length=64)
    namespace: Optional[str] = Field(default=None, max_length=63, pattern=r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")


def build_router(deps: Deps) -> APIRouter:
    router = APIRouter()

    @router.post("/api/estimate")
    @deps.limiter.limit("60/minute")
    async def post_estimate(request: Request, body: EstimateRequest, _=Depends(deps.verify_auth)):
        """Read-only: a POST only because it takes a job spec."""
        mine = namespaces(request, deps)
        ns = body.namespace or mine[0]
        if ns not in mine and not tenancy.is_admin(request):
            raise HTTPException(status_code=403, detail="not your namespace")
        spec = body.spec.model_dump(exclude_none=True)
        return await estimate(deps.k8s_custom, ns, spec, body.annotations, body.kind)

    return router
