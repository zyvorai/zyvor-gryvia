# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

"""In-app notifications, read-only.

Nothing is stored: the list is derived from the status of the jobs and workflows the caller may see and from the
threshold alerts of its budgets, so a deleted job's events disappear with it. Off unless GRYVIA_NOTIFICATIONS=1.
The webhook is sent by the ai-operator; the gateway never reads its Secret.
"""
import os
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, Query, Request

from .budgets import visible_to
from .common import Deps, list_items
from .tenancy import caller_tenant_names, is_admin
from .uiutil import list_all, parse_ts

# condition type -> (reason that means "about to be reclaimed", text)
IDLE = {
    "IdleGPU": ("IdleWarning", "is holding idle GPUs and may be reclaimed"),
    "IdleTimeoutActive": ("GPUIdle", "is idle and will be cancelled at its idle timeout"),
}
FINISHED = {"Succeeded": ("job.finished", "success", "finished"), "Failed": ("job.failed", "error", "failed")}


def enabled() -> bool:
    return os.environ.get("GRYVIA_NOTIFICATIONS", "") == "1"


def _item(typ: str, severity: str, kind: str, namespace: str, name: str, message: str, at: Any) -> Dict[str, Any]:
    return {"id": f"{typ}/{kind}/{namespace}/{name}/{at}", "type": typ, "severity": severity, "kind": kind,
            "namespace": namespace, "name": name, "message": message, "time": at}


def job_items(obj: Dict[str, Any], kind: str) -> List[Dict[str, Any]]:
    m, st = obj.get("metadata") or {}, obj.get("status") or {}
    ns, name, phase = m.get("namespace", ""), m.get("name", ""), st.get("phase")
    ref = f"{'Workflow' if kind == 'GryviaWorkflow' else 'Job'} {ns}/{name}"
    out = []

    def add(typ: str, severity: str, text: str, at: Any) -> None:
        if parse_ts(at):
            out.append(_item(typ, severity, kind, ns, name, f"{ref} {text}", at))

    add("job.started", "info", "started", st.get("startTime"))
    if phase in FINISHED:
        typ, severity, verb = FINISHED[phase]
        add(typ, severity, verb, st.get("completionTime") or m.get("creationTimestamp"))
    if phase == "Running":
        for c in st.get("conditions") or []:
            reason, text = IDLE.get(c.get("type"), (None, ""))
            if reason and c.get("status") == "True" and c.get("reason") == reason:
                add("job.idle", "warning", text, c.get("lastTransitionTime"))
    return out


def budget_items(obj: Dict[str, Any]) -> List[Dict[str, Any]]:
    name = (obj.get("metadata") or {}).get("name", "")
    out = []
    for a in (obj.get("status") or {}).get("alerts") or []:
        th, at = a.get("threshold"), a.get("timestamp")
        if isinstance(th, (int, float)) and parse_ts(at):
            out.append(_item("budget.threshold", "error" if th >= 100 else "warning", "GryviaBudget", "", name,
                             f"Budget {name} crossed {th:.0f}% of its limit", at))
    return out


def build_router(deps: Deps) -> APIRouter:
    router = APIRouter()

    @router.get("/api/notifications")
    @deps.limiter.limit("30/minute")
    async def list_notifications(request: Request, limit: int = Query(100, ge=1, le=500), _=Depends(deps.verify_auth)):
        if not enabled():
            return {"enabled": False, "items": []}
        items: List[Dict[str, Any]] = []
        for plural, kind in (("gryviaaijobs", "GryviaAIJob"), ("gryviaworkflows", "GryviaWorkflow")):
            for obj in await list_all(request, deps, plural):
                items.extend(job_items(obj, kind))
        budgets = await list_items(deps, "gryviabudgets")
        if not is_admin(request):
            mine = caller_tenant_names(request)
            budgets = [b for b in budgets if visible_to(b, mine)]
        for b in budgets:
            items.extend(budget_items(b))
        items.sort(key=lambda i: (parse_ts(i["time"]), i["id"]), reverse=True)
        return {"enabled": True, "items": items[:limit]}

    return router
