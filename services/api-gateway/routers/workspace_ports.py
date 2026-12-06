# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

"""Authenticated access to the declared ports of a GryviaWorkspace: /wsp/<namespace>/<name>/<port>/...

``spec.ports`` lists HTTP ports of the workload. ``POST /api/workspaces/{name}/ports/{port}/open`` (normal gateway
auth, tenant-scoped) returns a short-lived launch link; the first request with it sets a cookie limited to that one
port's path and redirects. Later HTTP and WebSocket requests carrying the cookie are forwarded to the workspace
Service with the path prefix removed. Only ports declared in ``spec.ports`` are reachable, and a cookie issued for
one port or workspace does not work for another. The cookie is not passed to the workload.
"""
import logging
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, urlencode

import anyio
import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse
from starlette.background import BackgroundTask

from .common import Deps, get_item
from .uiutil import find_one
from .workspace_proxy import (CACHE_TTL, HOP_BY_HOP, LAUNCH_PARAM, LAUNCH_TTL, OPEN_PHASES, SESSION_TTL, WS_SKIP,
                              _connect, _uid, sign, verify)

logger = logging.getLogger(__name__)

PLURAL = "gryviaworkspaces"
COOKIE_PREFIX = "gryvia_wp_"
OWN_COOKIES = (COOKIE_PREFIX, "gryvia_ws=")


def port_prefix(ns: str, name: str, port: int) -> str:
    return f"/wsp/{ns}/{name}/{port}/"


def declared_ports(obj: Dict[str, Any]) -> List[int]:
    out = []
    for p in (obj.get("spec") or {}).get("ports") or []:
        if isinstance(p, dict) and isinstance(p.get("port"), int):
            out.append(p["port"])
    return out


def upstream_base(obj: Dict[str, Any], ns: str, name: str, port: int) -> str:
    svc = (obj.get("status") or {}).get("serviceName") or f"{name}-workspace"
    return f"http://{svc}.{ns}.svc.cluster.local:{port}"


def _kind(port: int) -> str:
    return f"port:{port}"


def _strip_cookies(header: str) -> str:
    parts = [p.strip() for p in header.split(";") if p.strip()]
    return "; ".join(p for p in parts if not p.startswith(OWN_COOKIES))


DENIED_PAGE = (
    "<!doctype html><title>Workspace port</title><p>Open this port from the Gryvia dashboard (Workspaces) or with "
    "<code>gryvia workspace open NAME --port PORT</code>.</p>"
)


def build_router(deps: Deps) -> APIRouter:
    router = APIRouter()
    cache: Dict[Tuple[str, str], Tuple[float, Dict[str, Any]]] = {}

    def key() -> bytes:
        if not deps.workspace_proxy_key:
            raise HTTPException(status_code=503, detail="Workspace proxy is not configured "
                                "(apiGateway.workspaceProxy in the Helm chart)")
        return deps.workspace_proxy_key

    async def workspace(ns: str, name: str) -> Optional[Dict[str, Any]]:
        now = time.monotonic()
        hit = cache.get((ns, name))
        if hit and hit[0] > now:
            return hit[1]
        try:
            obj = await get_item(deps, PLURAL, name, namespace=ns)
        except HTTPException as exc:
            if exc.status_code == 404:
                cache.pop((ns, name), None)
                return None
            raise
        cache[(ns, name)] = (now + CACHE_TTL, obj)
        return obj

    @router.post("/api/workspaces/{name}/ports/{port}/open")
    @deps.limiter.limit("30/minute")
    async def open_port(request: Request, name: str, port: int, _=Depends(deps.verify_auth)):
        k = key()
        obj, ns = await find_one(request, deps, PLURAL, name)
        if port not in declared_ports(obj):
            raise HTTPException(status_code=404, detail=f"port {port} is not declared on workspace {name}")
        phase = (obj.get("status") or {}).get("phase")
        if phase not in OPEN_PHASES:
            raise HTTPException(status_code=409, detail=f"Workspace is {phase or 'not ready'}; "
                                "open it once it is Running")
        token = sign(k, _kind(port), ns, name, _uid(obj), LAUNCH_TTL)
        path = port_prefix(ns, name, port)
        base = ""
        for ps in (obj.get("status") or {}).get("ports") or []:
            url = ps.get("url") if isinstance(ps, dict) and ps.get("port") == port else None
            if isinstance(url, str) and url.startswith(("https://", "http://")) and url.endswith(path):
                base = url
        return {"url": f"{base or path}?{urlencode({LAUNCH_PARAM: token})}", "expiresIn": LAUNCH_TTL}

    async def authorize(ns: str, name: str, port: int, cookies: Dict[str, str]) -> Optional[Dict[str, Any]]:
        if not deps.workspace_proxy_key:
            return None
        obj = await workspace(ns, name)
        if obj is None or (obj.get("status") or {}).get("phase") not in OPEN_PHASES or port not in declared_ports(obj):
            return None
        sess = cookies.get(f"{COOKIE_PREFIX}{port}", "")
        if not verify(deps.workspace_proxy_key, sess, "session-" + _kind(port), ns, name, _uid(obj)):
            return None
        return obj

    def upstream_headers(obj: Dict[str, Any], ns: str, name: str, port: int, headers: Any,
                         skip: frozenset) -> Dict[str, str]:
        out: Dict[str, str] = {}
        for k, v in headers.items():
            lk = k.lower()
            if lk in skip:
                continue
            if lk == "cookie":
                v = _strip_cookies(v)
                if not v:
                    continue
            if lk == "origin":
                v = upstream_base(obj, ns, name, port)
            out[k] = v
        return out

    @router.get("/wsp/{ns}/{name}/{port}", include_in_schema=False)
    async def add_slash(request: Request, ns: str, name: str, port: int):
        query = request.url.query
        return RedirectResponse(port_prefix(ns, name, port) + (f"?{query}" if query else ""), status_code=307)

    @router.api_route("/wsp/{ns}/{name}/{port}/{rest:path}",
                      methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
                      include_in_schema=False)
    async def proxy_http(request: Request, ns: str, name: str, port: int, rest: str):
        launch = request.query_params.get(LAUNCH_PARAM)
        if launch is not None:
            if not deps.workspace_proxy_key:
                return HTMLResponse(DENIED_PAGE, status_code=503)
            obj = await workspace(ns, name)
            if (obj is None or port not in declared_ports(obj)
                    or not verify(deps.workspace_proxy_key, launch, _kind(port), ns, name, _uid(obj))):
                return HTMLResponse(DENIED_PAGE, status_code=401)
            query = urlencode([(k, v) for k, v in parse_qsl(request.url.query, keep_blank_values=True)
                               if k != LAUNCH_PARAM])
            resp = RedirectResponse(request.url.path + (f"?{query}" if query else ""), status_code=303)
            resp.set_cookie(f"{COOKIE_PREFIX}{port}",
                            sign(deps.workspace_proxy_key, "session-" + _kind(port), ns, name, _uid(obj),
                                 SESSION_TTL),
                            max_age=SESSION_TTL, path=port_prefix(ns, name, port), secure=True, httponly=True,
                            samesite="strict")
            return resp

        obj = await authorize(ns, name, port, request.cookies)
        if obj is None:
            return HTMLResponse(DENIED_PAGE, status_code=401)

        base = upstream_base(obj, ns, name, port)
        url = f"{base}/{rest}"
        has_body = "content-length" in request.headers or "transfer-encoding" in request.headers
        client = httpx.AsyncClient(transport=deps.workspace_transport, timeout=httpx.Timeout(300.0, connect=5.0))
        req = client.build_request(request.method, url, params=request.query_params.multi_items(),
                                   headers=upstream_headers(obj, ns, name, port, request.headers, HOP_BY_HOP),
                                   content=request.stream() if has_body else None)
        try:
            up = await client.send(req, stream=True)
        except httpx.HTTPError as exc:
            await client.aclose()
            logger.info("workspace %s/%s port %s upstream error: %s", ns, name, port, exc)
            return Response("The port is not reachable yet; try again in a moment.", status_code=502)

        headers: List[Tuple[str, str]] = []
        for k, v in up.headers.multi_items():
            lk = k.lower()
            if lk in ("transfer-encoding", "connection", "keep-alive"):
                continue
            if lk == "location":
                if v.startswith(base):
                    v = v[len(base):] or "/"
                if v.startswith("/") and not v.startswith("//"):
                    v = port_prefix(ns, name, port) + v.lstrip("/")
            if lk == "set-cookie" and v.lower().startswith(OWN_COOKIES):
                continue
            headers.append((k, v))

        async def close() -> None:
            await up.aclose()
            await client.aclose()

        body: Any = iter([up.content]) if up.is_stream_consumed else up.aiter_raw()
        resp = StreamingResponse(body, status_code=up.status_code, background=BackgroundTask(close))
        resp.raw_headers = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in headers]
        return resp

    @router.websocket("/wsp/{ns}/{name}/{port}/{rest:path}")
    async def proxy_ws(websocket: WebSocket, ns: str, name: str, port: int, rest: str):
        obj = await authorize(ns, name, port, websocket.cookies)
        if obj is None:
            await websocket.close(code=4401)
            return
        base = upstream_base(obj, ns, name, port)
        url = "ws" + base[len("http"):] + "/" + rest
        if websocket.url.query:
            url += "?" + websocket.url.query
        headers = upstream_headers(obj, ns, name, port, websocket.headers, WS_SKIP)
        cookie = _strip_cookies(websocket.headers.get("cookie", ""))
        if cookie:
            headers["Cookie"] = cookie
        protocols = [p.strip() for p in websocket.headers.get("sec-websocket-protocol", "").split(",") if p.strip()]
        connect = deps.workspace_ws_connect or _connect
        try:
            upstream = await connect(url, headers, protocols, base)
        except Exception as exc:  # noqa: BLE001 - any upstream failure closes the client side
            logger.info("workspace %s/%s port %s websocket upstream error: %s", ns, name, port, exc)
            await websocket.close(code=1011)
            return
        await websocket.accept(subprotocol=getattr(upstream, "subprotocol", None))

        async def client_to_upstream(scope: anyio.CancelScope) -> None:
            try:
                while True:
                    msg = await websocket.receive()
                    if msg["type"] == "websocket.disconnect":
                        return
                    data = msg.get("bytes") if msg.get("bytes") is not None else msg.get("text")
                    if data is not None:
                        await upstream.send(data)
            finally:
                scope.cancel()

        async def upstream_to_client(scope: anyio.CancelScope) -> None:
            try:
                async for data in upstream:
                    if isinstance(data, bytes):
                        await websocket.send_bytes(data)
                    else:
                        await websocket.send_text(data)
                await websocket.close()
            finally:
                scope.cancel()

        try:
            async with anyio.create_task_group() as tg:
                tg.start_soon(client_to_upstream, tg.cancel_scope)
                tg.start_soon(upstream_to_client, tg.cancel_scope)
        except Exception as exc:  # noqa: BLE001 - either side going away ends the bridge
            logger.debug("workspace %s/%s port %s websocket ended: %s", ns, name, port, exc)
        finally:
            with anyio.CancelScope(shield=True):
                await upstream.close()

    return router
