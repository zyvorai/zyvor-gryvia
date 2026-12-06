# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

"""GPU pools (GryviaGpuPool, cluster-scoped), read-only.

Admins see every pool. Status is written by the gpu-operator reconciler.
"""
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, Request

from .common import Deps, list_items

PLURAL = "gryviagpupools"


def to_ui(obj: Dict[str, Any]) -> Dict[str, Any]:
    s, st = obj.get("spec") or {}, obj.get("status") or {}
    return {
        "name": (obj.get("metadata") or {}).get("name", ""),
        "nodeSelector": s.get("nodeSelector") or {},
        "sharingRatio": s.get("sharingRatio", 1.0),
        "isolation": s.get("isolation", ""),
        "overcommit": s.get("overcommit", "none"),
        "maxVGpusPerCard": s.get("maxVGpusPerCard", 0),
        "allowedTenants": s.get("allowedTenants") or [],
        "sharingPolicyRef": s.get("sharingPolicyRef", ""),
        "physicalGPUs": st.get("physicalGPUs", 0),
        "allocatedVGpus": st.get("allocatedVGpus", 0),
        "effectiveCapacity": st.get("effectiveCapacity", 0),
        "utilization": st.get("utilization", 0.0),
        "nodes": st.get("nodes") or [],
    }


def build_router(deps: Deps) -> APIRouter:
    router = APIRouter()

    @router.get("/api/pools")
    @deps.limiter.limit("30/minute")
    async def list_pools(request: Request, _=Depends(deps.verify_auth)):
        items = await list_items(deps, PLURAL)
        items.sort(key=lambda o: (o.get("metadata") or {}).get("name", ""))
        return {"items": [to_ui(o) for o in items]}

    return router
