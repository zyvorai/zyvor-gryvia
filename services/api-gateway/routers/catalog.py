# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

"""GPU SKU catalog (GryviaGpuSku, cluster-scoped price sheet).

Any authenticated user can read the catalog; a tenant sees only enabled SKUs and, when its
GryviaTenant sets ``spec.allowedSkus``, only those (matched by SKU name or gpuType). Writes are admin only.
"""
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .common import Deps, create_item, delete_item, get_item, list_items, patch_item, require_admin
from .pricing import SKU_PLURAL, price_for
from .tenancy import caller_tenants, is_admin
from .uiutil import NAME_MAX, NAME_PATTERN, meta, prune

KIND = "GryviaGpuSku"
GPU_TYPE = r"^[A-Za-z0-9][A-Za-z0-9._-]*$"


LABEL = r"^[A-Za-z0-9]([-A-Za-z0-9._]{0,61}[A-Za-z0-9])?$"


class SkuPrice(BaseModel):
    """A price for a region and/or tier (GryviaGpuSku spec.prices)."""
    model_config = ConfigDict(extra="forbid")

    region: Optional[str] = Field(default=None, pattern=LABEL)
    tier: Optional[str] = Field(default=None, pattern=LABEL)
    hourlyRate: float = Field(ge=0, le=1_000_000, allow_inf_nan=False)
    currency: Optional[str] = Field(default=None, pattern=r"^[A-Z]{3}$")  # empty: the SKU's currency

    @model_validator(mode="after")
    def _keyed(self):
        if not self.region and not self.tier:
            raise ValueError("a price needs a region, a tier or both")
        return self


class SkuFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    gpuType: str = Field(min_length=1, max_length=63, pattern=GPU_TYPE)
    gpusPerUnit: int = Field(default=1, ge=1, le=1024)
    hourlyRate: float = Field(ge=0, le=1_000_000)  # per GPU-hour
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    spotDiscount: int = Field(default=0, ge=0, le=100)
    description: str = Field(default="", max_length=512)
    enabled: bool = True
    memoryGiB: Optional[int] = Field(default=None, ge=1, le=4096)  # VRAM of one GPU
    billingBasis: Optional[Literal["share", "vram", "max"]] = None
    prices: Optional[List[SkuPrice]] = Field(default=None, max_length=64)  # region / tier prices

    @model_validator(mode="after")
    def _basis_needs_memory(self):
        if self.billingBasis in ("vram", "max") and not self.memoryGiB:
            raise ValueError("billingBasis vram or max needs memoryGiB")
        keys = [((p.region or "").lower(), (p.tier or "").lower()) for p in self.prices or []]
        if len(keys) != len(set(keys)):
            raise ValueError("two prices have the same region and tier")
        return self

    def to_spec(self, partial: bool = False) -> Dict[str, Any]:
        spec = self.model_dump()
        # memoryGiB and billingBasis left out of the request: keep what the SKU has. Sent as null: remove it.
        names = ["memoryGiB", "billingBasis", "prices"]
        if partial:
            # An update (PUT) is a merge patch: every field the body leaves out keeps its stored value instead of
            # taking the model default (which used to reset spotDiscount, description, ... on any partial PUT).
            names = [n for n in spec if n not in ("gpuType", "hourlyRate")]
        for name in names:
            if name not in self.model_fields_set:
                spec.pop(name)
        if spec.get("prices") is not None:
            spec["prices"] = [{k: v for k, v in p.items() if v is not None} for p in spec["prices"]]
        return spec


class CreateSku(SkuFields):
    name: str = Field(min_length=1, max_length=NAME_MAX, pattern=NAME_PATTERN)


def vram_rate(spec: Dict[str, Any]) -> Optional[float]:
    """Price of one VRAM GiB-hour: hourlyRate / memoryGiB; None when the SKU does not declare its memory."""
    rate, mem = spec.get("hourlyRate"), spec.get("memoryGiB")
    if not isinstance(rate, (int, float)) or not isinstance(mem, int) or mem <= 0:
        return None
    return round(rate / mem, 8)


def to_ui(obj: Dict[str, Any], pricing: Optional["tuple[str, str]"] = None) -> Dict[str, Any]:
    """``pricing`` is a (region, tier) pair: the entry also carries ``effectivePrice`` for it."""
    s = obj.get("spec") or {}
    return {
        "metadata": meta(obj),
        "spec": prune({
            "gpuType": s.get("gpuType"),
            "gpusPerUnit": s.get("gpusPerUnit", 1),
            "hourlyRate": s.get("hourlyRate", 0),
            "currency": s.get("currency") or "USD",
            "spotDiscount": s.get("spotDiscount", 0),
            "description": s.get("description", ""),
            "enabled": s.get("enabled", True) is not False,
            "memoryGiB": s.get("memoryGiB"),
            "billingBasis": s.get("billingBasis"),
            "vramGiBHourlyRate": vram_rate(s),
            "prices": s.get("prices") or None,
            "effectivePrice": price_for(s, *pricing) if pricing is not None else None,
        }),
    }


def allowed_for(tenants: List[Dict[str, Any]]) -> Optional[set]:
    """Union of allowedSkus over the caller's tenants; None (no restriction) if any tenant lists none."""
    allowed: set = set()
    for t in tenants:
        lst = (t.get("spec") or {}).get("allowedSkus") or []
        if not lst:
            return None
        allowed.update(x for x in lst if isinstance(x, str))
    return allowed


def visible(sku: Dict[str, Any], allowed: Optional[set]) -> bool:
    spec = sku.get("spec") or {}
    if spec.get("enabled", True) is False:
        return False
    if allowed is None:
        return True
    return (sku.get("metadata") or {}).get("name") in allowed or spec.get("gpuType") in allowed


def build_router(deps: Deps) -> APIRouter:
    router = APIRouter()

    async def _visible_filter(request: Request):
        """None for admins (see everything), else a predicate for the tenant's view."""
        if is_admin(request):
            return None
        allowed = allowed_for(await caller_tenants(request, deps.k8s_custom))
        return lambda sku: visible(sku, allowed)

    async def _pricing(request: Request, region: Optional[str], tier: Optional[str]) -> Optional["tuple[str, str]"]:
        """The (region, tier) to price for: the query (what-if) or, for a tenant user with one tenant, that
        tenant's billing region and tier; None when neither is known."""
        if region or tier:
            return region or "", tier or ""
        if is_admin(request):
            return None
        mine = await caller_tenants(request, deps.k8s_custom)
        if len(mine) != 1:
            return None
        b = (mine[0].get("spec") or {}).get("billing") or {}
        return b.get("region") or "", b.get("tier") or ""

    def _view(request: Request, obj: Dict[str, Any], pricing) -> Dict[str, Any]:
        out = to_ui(obj, pricing)
        if not is_admin(request):  # the full price book is the provider's; a tenant sees its own price
            out["spec"].pop("prices", None)
        return out

    @router.get("/api/skus")
    @deps.limiter.limit("30/minute")
    async def list_skus(request: Request, region: Optional[str] = Query(default=None, max_length=63, pattern=LABEL),
                        tier: Optional[str] = Query(default=None, max_length=63, pattern=LABEL),
                        _=Depends(deps.verify_auth)):
        pred = await _visible_filter(request)
        items = await list_items(deps, SKU_PLURAL)
        if pred:
            items = [o for o in items if pred(o)]
        items.sort(key=lambda o: (o.get("metadata") or {}).get("name", ""))
        pricing = await _pricing(request, region, tier)
        return {"items": [_view(request, o, pricing) for o in items]}

    @router.get("/api/skus/{name}")
    @deps.limiter.limit("30/minute")
    async def get_sku(request: Request, name: str, region: Optional[str] = Query(default=None, max_length=63, pattern=LABEL),
                      tier: Optional[str] = Query(default=None, max_length=63, pattern=LABEL),
                      _=Depends(deps.verify_auth)):
        pred = await _visible_filter(request)
        obj = await get_item(deps, SKU_PLURAL, name)
        if pred and not pred(obj):
            raise HTTPException(status_code=404, detail=f"{SKU_PLURAL}/{name}: Not Found")
        return _view(request, obj, await _pricing(request, region, tier))

    @router.post("/api/skus", status_code=201)
    @deps.limiter.limit("10/minute")
    async def create_sku(request: Request, body: CreateSku, _=Depends(deps.verify_auth),
                         __=Depends(require_admin)):
        spec = {k: v for k, v in body.to_spec().items() if v is not None}
        spec.pop("name", None)
        return to_ui(await create_item(deps, SKU_PLURAL, KIND, body.name, spec))

    @router.put("/api/skus/{name}")
    @deps.limiter.limit("10/minute")
    async def update_sku(request: Request, body: SkuFields, name: str, _=Depends(deps.verify_auth),
                         __=Depends(require_admin)):
        await get_item(deps, SKU_PLURAL, name)  # 404 when missing
        return to_ui(await patch_item(deps, SKU_PLURAL, name, {"spec": body.to_spec(partial=True)}))

    @router.delete("/api/skus/{name}")
    @deps.limiter.limit("10/minute")
    async def delete_sku(request: Request, name: str, _=Depends(deps.verify_auth), __=Depends(require_admin)):
        await delete_item(deps, SKU_PLURAL, name)
        return {"status": "deleted", "name": name}

    return router
