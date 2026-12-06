# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

"""GPU pools (GryviaGpuPool, cluster-scoped).

Lists pools with physical GPUs, allocated vGPUs, effective capacity and utilization.
Admins see every pool; tenant users see pools that allow their tenant (or all).
"""
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, Request

from .common import Deps, list_items
from .tenancy import caller_tenant_names, is_admin

PLURAL = "gryviagpupools"


def visible_to(obj: Dict[str, Any], tenants: List[str]) -> bool:
    allowed = ((obj.get("spec") or {}).get("allowedTenants") or [])
    if not allowed or "*" in allowed:
        return True
    return any(t in allowed for t in tenants)


def to_ui(obj: Dict[str, Any]) -> Dict[str, Any]:
    meta = obj.get("metadata") or {}
    spec = obj.get("spec") or {}
    status = obj.get("status") or {}
    return {
        "metadata": {"name": meta.get("name", "")},
        "spec": {
            "isolation": spec.get("isolation"),
            "sharingRatio": spec.get("sharingRatio"),
            "overcommit": spec.get("overcommit"),
            "allowedTenants": spec.get("allowedTenants") or [],
            "maxVGpusPerCard": spec.get("maxVGpusPerCard"),
            "sharingPolicyRef": spec.get("sharingPolicyRef"),
        },
        "status": {
            "physicalGPUs": status.get("physicalGPUs", 0),
            "allocatedVGpus": status.get("allocatedVGpus", 0),
            "effectiveCapacity": status.get("effectiveCapacity", 0),
            "utilization": status.get("utilization", 0.0),
            "nodes": status.get("nodes") or [],
        },
    }


def build_router(deps: Deps) -> APIRouter:
    router = APIRouter()

    @router.get("/api/pools")
    @deps.limiter.limit("60/minute")
    async def list_pools(request: Request, _=Depends(deps.verify_auth)):
        items = await list_items(deps, PLURAL)
        if not is_admin(request):
            mine = caller_tenant_names(request)
            items = [o for o in items if visible_to(o, mine)]
        items.sort(key=lambda o: (o.get("metadata") or {}).get("name", ""))
        return {"items": [to_ui(o) for o in items]}

    return router
