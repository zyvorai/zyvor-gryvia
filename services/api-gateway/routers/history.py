# Copyright 2027 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

"""Metric history for the dashboard charts: GPU utilisation and memory, queue depth and recorded spend.

Every value comes from the platform's Prometheus (``Deps.prom_range_fetch``). A step without a sample is
returned as ``null`` and a request with no samples at all as ``available: false`` with a reason: a value is
never filled in or assumed to be zero.

Sources: dcgm-exporter (DCGM_FI_DEV_*) and the quota operator (gryvia_quota_queued_jobs,
gryvia_usage_cost_total). See docs/metric-history.md.
"""
import json
import logging
import math
import re
import time
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from .common import Deps, http_error, list_items, run
from .tenancy import caller_tenant_names, is_admin
from .uiutil import NAME_PATTERN, find_one, namespaces, parse_ts

logger = logging.getLogger(__name__)

# range -> (seconds, step seconds)
RANGES = {"1h": (3600, 60), "6h": (21600, 300), "24h": (86400, 900), "7d": (604800, 3600), "30d": (2592000, 14400)}
MAX_SERIES = 64
JOB_LABEL = "gryvia.io/job"
_DOTTED_NAME = r"^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$"

NO_PROMETHEUS = "no Prometheus is configured for the gateway"
QUERY_FAILED = "Prometheus could not be reached or did not answer the query"
NO_DCGM = ("Prometheus has no GPU samples for this range. dcgm-exporter must run on the GPU nodes "
           "and Prometheus must scrape it")
NO_QUEUE = ("Prometheus has no queue samples for this range. The quota operator must be scraped, "
            "and only teams with a GryviaQuota are counted")
NO_SPEND = ("Prometheus has no recorded-cost samples for this range. The quota operator must be scraped "
            "and usage records must exist")


def _alternation(values: List[str]) -> str:
    """A PromQL string literal holding a regexp that matches exactly one of ``values``."""
    return json.dumps("|".join(re.escape(v) for v in values))


def _pod_selectors(nss: List[str], pods: Optional[List[str]] = None) -> List[str]:
    """Label matchers for DCGM series of these namespaces (and pods). Without honorLabels Prometheus keeps the
    workload's labels as exported_namespace/exported_pod and ``namespace`` is the exporter's own, so the two
    forms are kept apart."""
    ns = _alternation(nss)
    plain = [f"namespace=~{ns}", 'exported_namespace=""']
    exported = [f"exported_namespace=~{ns}"]
    if pods is not None:
        plain.append(f"pod=~{_alternation(pods)}")
        exported.append(f"exported_pod=~{_alternation(pods)}")
    return [",".join(plain), ",".join(exported)]


def _node_selectors(node: str) -> List[str]:
    return [f"Hostname={json.dumps(node)}", f"node={json.dumps(node)}"]


def _vector(metric: str, selectors: Optional[List[str]], window: int) -> str:
    """Each series of ``metric`` averaged over ``window`` seconds, restricted to any of ``selectors``."""
    if not selectors:
        return f"avg_over_time({metric}[{window}s])"
    return "(" + " or ".join(f"avg_over_time({metric}{{{s}}}[{window}s])" for s in selectors) + ")"


def gpu_query(metric: str, selectors: Optional[List[str]], step: int, per_gpu: bool) -> str:
    window = max(step, 120)  # wide enough to hold a sample at common scrape intervals
    by = " by (gpu)" if per_gpu else ""
    if metric == "utilization":
        return f"avg{by} ({_vector('DCGM_FI_DEV_GPU_UTIL', selectors, window)})"
    used = f"sum{by} ({_vector('DCGM_FI_DEV_FB_USED', selectors, window)})"
    free = f"sum{by} ({_vector('DCGM_FI_DEV_FB_FREE', selectors, window)})"
    return f"100 * {used} / ({used} + {free})"


def queue_query(teams: Optional[List[str]], step: int) -> str:
    sel = "" if teams is None else f"{{team=~{_alternation(teams)}}}"
    # max by (team): every operator replica exports the same series
    return f"sum(max by (team) (max_over_time(gryvia_quota_queued_jobs{sel}[{max(step, 120)}s])))"


def spend_query(tenants: Optional[List[str]]) -> str:
    sel = "" if tenants is None else f"{{tenant=~{_alternation(tenants)}}}"
    return f"sum by (currency) (max by (tenant, sku, currency) (gryvia_usage_cost_total{sel}))"


def to_series(result: List[Dict[str, Any]], start: int, end: int, step: int, *, label: Optional[str],
              name: str, maximum: Optional[float] = None) -> List[Dict[str, Any]]:
    """Prometheus matrix -> one point per step from start to end; steps without a valid sample are None."""
    out = []
    for item in result[:MAX_SERIES]:
        values: Dict[int, float] = {}
        for pair in item.get("values") or []:
            try:
                at, value = float(pair[0]), float(pair[1])
            except (IndexError, TypeError, ValueError):
                continue
            if not math.isfinite(value) or value < 0 or (maximum is not None and value > maximum):
                continue
            values[round((at - start) / step)] = value
        if not values:
            continue
        key = (item.get("metric") or {}).get(label) if label else None
        series_name = name.format(key) if key is not None else name.format("").strip()
        out.append({"name": series_name,
                    "points": [{"t": (start + i * step) * 1000,
                                "v": round(values[i], 2) if i in values else None}
                               for i in range((end - start) // step + 1)]})
    out.sort(key=lambda s: (len(s["name"]), s["name"]))  # GPU 2 before GPU 10
    return out


def build_router(deps: Deps) -> APIRouter:
    router = APIRouter()

    async def _job_selectors(request: Request, name: str) -> tuple:
        """(selectors, creation time, reason). The job must be visible to the caller."""
        job, ns = await find_one(request, deps, "gryviaaijobs", name)
        try:
            res = await run(deps.k8s_core.list_namespaced_pod, ns, label_selector=f"{JOB_LABEL}={name}")
        except Exception as exc:  # noqa: BLE001
            raise http_error(exc, f"list pods of job {name}") from exc
        pods = sorted(p.metadata.name for p in (getattr(res, "items", None) or []))
        if not pods:
            return None, None, "the job has no pods, so GPU samples cannot be attributed to it"
        created = parse_ts((job.get("metadata") or {}).get("creationTimestamp"))
        return _pod_selectors([ns], pods), created, None

    async def _caller_teams(request: Request) -> List[str]:
        mine = set(namespaces(request, deps))
        teams = []
        for quota in await list_items(deps, "gryviaquotas"):
            spec = quota.get("spec") or {}
            if mine.intersection(spec.get("namespaces") or []):
                teams.append(spec.get("team") or quota["metadata"]["name"])
        return sorted(teams)

    @router.get("/api/metrics/history")
    @deps.limiter.limit("60/minute")
    async def metric_history(
        request: Request,
        metric: Literal["utilization", "memory", "queue", "spend"],
        span: str = Query("24h", alias="range", pattern="^(1h|6h|24h|7d|30d)$"),
        job: Optional[str] = Query(None, max_length=63, pattern=NAME_PATTERN),
        node: Optional[str] = Query(None, max_length=253, pattern=_DOTTED_NAME),
        _=Depends(deps.verify_auth),
    ):
        gpu = metric in ("utilization", "memory")
        if job and node:
            raise HTTPException(status_code=400, detail="Give job or node, not both")
        if (job or node) and not gpu:
            raise HTTPException(status_code=400, detail=f"{metric} history has no per-job or per-node view")
        if node and not is_admin(request):
            raise HTTPException(status_code=403, detail="This action requires a provider administrator")

        seconds, step = RANGES[span]
        end = int(time.time()) // step * step
        start = end - seconds
        unit = {"utilization": "percent", "memory": "percent", "queue": "jobs", "spend": "cost"}[metric]
        body: Dict[str, Any] = {"metric": metric, "range": span, "step": step, "unit": unit,
                                "from": start * 1000, "to": end * 1000, "available": False, "series": []}

        def unavailable(reason: str) -> Dict[str, Any]:
            return {**body, "reason": reason}

        label: Optional[str] = None
        maximum: Optional[float] = None
        if gpu:
            selectors: Optional[List[str]] = None
            since: Optional[float] = None
            if job:
                selectors, since, reason = await _job_selectors(request, job)
                if reason:
                    return unavailable(reason)
            elif node:
                selectors, label = _node_selectors(node), "gpu"
            elif not is_admin(request):
                selectors = _pod_selectors(namespaces(request, deps))
            query = gpu_query(metric, selectors, step, per_gpu=node is not None)
            name = "GPU {}" if node else ("This job" if job else "All GPUs" if is_admin(request) else "Your GPUs")
            maximum, empty = 100.0, NO_DCGM
        elif metric == "queue":
            since = None
            teams = None if is_admin(request) else await _caller_teams(request)
            if teams == []:
                return unavailable("no team quota covers your namespaces, so there is no queue depth to show")
            query, name, empty = queue_query(teams, step), "Queued jobs", NO_QUEUE
        else:
            since = None
            tenants = None if is_admin(request) else caller_tenant_names(request)
            if tenants == []:
                return unavailable("your account is not linked to a tenant, so spend cannot be attributed to you")
            query, name, label, empty = spend_query(tenants), "{}", "currency", NO_SPEND

        if deps.prom_range_fetch is None:
            return unavailable(NO_PROMETHEUS)
        try:
            result = await deps.prom_range_fetch(query, start, end, step)
        except Exception as exc:  # noqa: BLE001 - the message may hold the Prometheus URL
            logger.warning("metric history query failed: %s", type(exc).__name__)
            return unavailable(QUERY_FAILED)
        series = to_series(result or [], start, end, step, label=label, name=name, maximum=maximum)
        if since is not None:  # an earlier job of the same name may have had pods of the same name
            for s in series:
                for p in s["points"]:
                    if p["t"] < since.timestamp() * 1000:
                        p["v"] = None
            series = [s for s in series if any(p["v"] is not None for p in s["points"])]
        if not series:
            return unavailable(empty)
        return {**body, "available": True, "series": series}

    return router
