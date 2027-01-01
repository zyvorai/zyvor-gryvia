# Copyright 2027 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

"""Budgets (GryviaBudget, cluster-scoped), read-only.

Admins see every budget; a tenant user sees only budgets whose scope name is one of its tenants or its
``tenant-<name>`` namespace. Status values are written by the quota operator.
"""
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Request

from .burndown import burndown
from .common import Deps, get_item, list_items
from .tenancy import caller_tenant_names, is_admin, namespace_of

PLURAL = "gryviabudgets"


def scope_of(budget: Dict[str, Any], quotas: List[Dict[str, Any]]) -> Optional[Tuple[List[str], str]]:
    """(namespaces, tenant) whose usage counts, like the operator's budget.ScopeFor; None when unsupported."""
    scope = (budget.get("spec") or {}).get("scope") or {}
    kind, name = str(scope.get("type") or "").lower(), str(scope.get("name") or "")
    if kind == "namespace":
        return [name], ""
    if kind == "tenant":
        return [namespace_of(name)], name
    if kind == "team":
        return [n for q in quotas if (q.get("spec") or {}).get("team") == name
                for n in (q.get("spec") or {}).get("namespaces") or []], name
    return None


def visible_to(obj: Dict[str, Any], tenants: List[str]) -> bool:
    name = ((obj.get("spec") or {}).get("scope") or {}).get("name", "")
    return bool(name) and any(name in (t, namespace_of(t)) for t in tenants)


def to_ui(obj: Dict[str, Any]) -> Dict[str, Any]:
    s, st = obj.get("spec") or {}, obj.get("status") or {}
    scope, per, lim = s.get("scope") or {}, s.get("period") or {}, s.get("limits") or {}
    enf, use = s.get("enforcement"), st.get("usage") or {}
    cur, fc = st.get("currentPeriod") or {}, st.get("forecast") or {}
    return {
        "name": (obj.get("metadata") or {}).get("name", ""),
        "scope": {"type": scope.get("type", ""), "name": scope.get("name", "")},
        "period": {"type": per.get("type", ""), "startDate": per.get("startDate"), "endDate": per.get("endDate")},
        "limits": {"costUSD": lim.get("costUSD", 0), "gpuHours": lim.get("gpuHours", 0)},
        "enforcement": ({"enabled": bool(enf.get("enabled", False)), "action": enf.get("action", "")}
                        if enf else None),
        # without a usage report nothing is known: not $0 spent, and not a healthy "active"
        "reported": st.get("usage") is not None,
        "state": st.get("state") or ("active" if st.get("usage") is not None else "unknown"),
        "usage": {"costUSD": use.get("costUSD", 0), "gpuHours": use.get("gpuHours", 0)},
        "utilization": {"costPercent": (st.get("utilization") or {}).get("costPercent", 0)},
        "forecast": {"projectedCostUSD": fc.get("projectedCostUSD", 0),
                     "budgetSufficient": bool(fc.get("budgetSufficient", False))},
        "currentPeriod": {"startDate": cur.get("startDate"), "endDate": cur.get("endDate"),
                          "daysRemaining": cur.get("daysRemaining", 0)},
    }


def build_router(deps: Deps) -> APIRouter:
    router = APIRouter()

    @router.get("/api/budgets")
    @deps.limiter.limit("30/minute")
    async def list_budgets(request: Request, _=Depends(deps.verify_auth)):
        items = await list_items(deps, PLURAL)
        if not is_admin(request):
            mine = caller_tenant_names(request)
            items = [o for o in items if visible_to(o, mine)]
        items.sort(key=lambda o: (o.get("metadata") or {}).get("name", ""))
        return {"items": [to_ui(o) for o in items]}

    @router.get("/api/budgets/{name}/burndown")
    @deps.limiter.limit("30/minute")
    async def get_burndown(request: Request, name: str, _=Depends(deps.verify_auth)):
        budget = await get_item(deps, PLURAL, name)
        if not is_admin(request) and not visible_to(budget, caller_tenant_names(request)):
            raise HTTPException(status_code=404, detail=f"{PLURAL}/{name}: Not Found")
        scope = scope_of(budget, await list_items(deps, "gryviaquotas"))
        if scope is None:
            return {"name": name, "available": False, "unit": "USD", "limit": None, "points": [], "forecast": None,
                    "reason": "this scope type has no usage attribution (supported: team, tenant, namespace)"}
        return burndown(budget, await list_items(deps, "gryviausagerecords"), scope)

    return router
