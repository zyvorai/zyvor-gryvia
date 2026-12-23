# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

"""Workspace routes (GryviaWorkspace, namespaced) for the dashboard."""
import re
from typing import Any, Dict, List, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from kubernetes.client.exceptions import ApiException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .common import Deps, create_item, delete_item, http_error, patch_item, run
from .jobs import _clean_line
from .uiutil import NAME_MAX, NAME_PATTERN, find_one, fmt_duration, list_all, meta, namespaces, prune

PLURAL = "gryviaworkspaces"
KIND = "GryviaWorkspace"
_TIMEOUT_RE = re.compile(r"^([1-9][0-9]{0,4})([mh])$")


class PortSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    port: int = Field(ge=1, le=65535)
    name: str = Field(default="", max_length=15, pattern=r"^([a-z0-9]([-a-z0-9]*[a-z0-9])?)?$")


class CreateWorkspace(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=NAME_MAX, pattern=NAME_PATTERN)
    type: Literal["jupyter", "vscode", "app"]
    gpuCount: int = Field(default=0, ge=0, le=64)
    gpuType: str = Field(default="", max_length=63, pattern=r"^([A-Za-z0-9][A-Za-z0-9._-]*)?$")
    storageSize: str = Field(default="", pattern=r"^([1-9][0-9]{0,5}(Mi|Gi|Ti))?$")
    idleTimeout: str = Field(default="", max_length=8, pattern=r"^(([1-9][0-9]{0,4})[mh])?$")
    # type "app" runs any HTTP image: image and ports are required and the first port is the main one.
    image: str = Field(default="", max_length=512, pattern=r"^([^\s]+)?$")
    ports: List[PortSpec] = Field(default_factory=list, max_length=16)

    @model_validator(mode="after")
    def _app_needs_image_and_ports(self) -> "CreateWorkspace":
        if self.type == "app" and not (self.image and self.ports):
            raise ValueError("type app needs image and at least one port")
        nums = [p.port for p in self.ports]
        if len(set(nums)) != len(nums):
            raise ValueError("ports must be unique")
        if self.type == "jupyter" and 8888 in nums or self.type == "vscode" and 8080 in nums:
            raise ValueError("that port is already served by the workspace itself")
        return self


def _idle_minutes(value: str) -> int:
    m = _TIMEOUT_RE.match(value)
    assert m
    n = int(m.group(1))
    return n * 60 if m.group(2) == "h" else n


def to_ui(obj: Dict[str, Any]) -> Dict[str, Any]:
    spec, st = obj.get("spec") or {}, obj.get("status") or {}
    idle = spec.get("idleTimeoutMinutes")
    running = st.get("phase") in ("Running", "Idle")
    return {
        "metadata": meta(obj),
        "spec": prune({
            "type": spec.get("type"),
            "gpuCount": spec.get("gpuCount"),
            "gpuType": spec.get("gpuType"),
            "storageSize": spec.get("storage"),
            "idleTimeout": f"{idle}m" if idle else None,
            "image": spec.get("image") if spec.get("type") == "app" else None,
            "ports": [prune({"name": p.get("name") or None, "port": p.get("port")})
                      for p in spec.get("ports") or [] if isinstance(p, dict)] or None,
        }),
        "status": prune({
            "phase": st.get("phase"),
            "message": st.get("message") if isinstance(st.get("message"), str) and st.get("message") else None,
            "url": st.get("url"),
            "uptime": fmt_duration(st.get("startTime")) if running else None,
            "lastActivity": st.get("lastActivity"),
            "ports": [prune({"name": p.get("name"), "port": p.get("port"), "primary": p.get("primary") or None,
                             "url": p.get("url")})
                      for p in st.get("ports") or [] if isinstance(p, dict)] or None,
        }),
    }


def build_router(deps: Deps) -> APIRouter:
    router = APIRouter()

    @router.get("/api/workspaces")
    @deps.limiter.limit("30/minute")
    async def list_workspaces(request: Request, _=Depends(deps.verify_auth)):
        return {"items": [to_ui(o) for o in await list_all(request, deps, PLURAL)]}

    @router.get("/api/workspaces/{name}")
    @deps.limiter.limit("30/minute")
    async def get_workspace(request: Request, name: str, _=Depends(deps.verify_auth)):
        obj, _ns = await find_one(request, deps, PLURAL, name)
        return to_ui(obj)

    @router.post("/api/workspaces", status_code=201)
    @deps.limiter.limit("10/minute")
    async def create_workspace(request: Request, body: CreateWorkspace, _=Depends(deps.verify_auth)):
        spec: Dict[str, Any] = {"type": body.type}
        if body.gpuCount:
            spec["gpuCount"] = body.gpuCount
        if body.gpuType:
            spec["gpuType"] = body.gpuType
        if body.storageSize:
            spec["storage"] = body.storageSize
        if body.idleTimeout:
            spec["idleTimeoutMinutes"] = _idle_minutes(body.idleTimeout)
        if body.image:
            spec["image"] = body.image
        if body.ports:
            spec["ports"] = [{"port": p.port, **({"name": p.name} if p.name else {})} for p in body.ports]
        ns = namespaces(request, deps)[0]
        return to_ui(await create_item(deps, PLURAL, KIND, body.name, spec, namespace=ns))

    @router.delete("/api/workspaces/{name}")
    @deps.limiter.limit("10/minute")
    async def delete_workspace(request: Request, name: str, _=Depends(deps.verify_auth)):
        _obj, ns = await find_one(request, deps, PLURAL, name)
        await delete_item(deps, PLURAL, name, namespace=ns)
        return {"status": "deleted", "name": name}

    async def _set_paused(request: Request, name: str, paused: bool) -> Dict[str, Any]:
        _obj, ns = await find_one(request, deps, PLURAL, name)
        await patch_item(deps, PLURAL, name, {"spec": {"paused": paused}}, namespace=ns)
        return {"status": "paused" if paused else "resumed", "name": name}

    @router.post("/api/workspaces/{name}/pause")
    @deps.limiter.limit("10/minute")
    async def pause_workspace(request: Request, name: str, _=Depends(deps.verify_auth)):
        return await _set_paused(request, name, True)

    @router.post("/api/workspaces/{name}/resume")
    @deps.limiter.limit("10/minute")
    async def resume_workspace(request: Request, name: str, _=Depends(deps.verify_auth)):
        return await _set_paused(request, name, False)

    @router.get("/api/workspaces/{name}/logs")
    @deps.limiter.limit("60/minute")
    async def workspace_logs(request: Request, name: str, tail: int = Query(default=200, ge=1, le=2000),
                             _=Depends(deps.verify_auth)):
        """Recent log lines of the workspace container (the pod exists while the workspace is not paused)."""
        obj, ns = await find_one(request, deps, PLURAL, name)
        pod = (obj.get("status") or {}).get("podName")
        if not pod:
            return {"pod": None, "container": None, "lines": [], "truncated": False,
                    "message": "the workspace has no pod (paused or not started yet)"}
        try:
            raw = await run(deps.k8s_core.read_namespaced_pod_log, pod, ns, container="workspace",
                            tail_lines=tail + 1, timestamps=True)
        except ApiException as exc:
            if exc.status == 400:
                return {"pod": pod, "container": "workspace", "lines": [], "truncated": False,
                        "message": "container is not running yet"}
            if exc.status == 404:
                raise HTTPException(status_code=404, detail=f"pod {pod}: Not Found") from exc
            raise http_error(exc, f"read logs of pod {pod}") from exc
        except Exception as exc:  # noqa: BLE001
            raise http_error(exc, f"read logs of pod {pod}") from exc
        lines = raw.split("\n") if isinstance(raw, str) else []
        if lines and lines[-1] == "":
            lines.pop()
        truncated = len(lines) > tail
        if truncated:
            lines = lines[-tail:]
        return {"pod": pod, "container": "workspace", "lines": [_clean_line(ln) for ln in lines],
                "truncated": truncated}

    return router
