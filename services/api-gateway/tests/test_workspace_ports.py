# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import asyncio
import time
from urllib.parse import urlparse

import httpx
import pytest
from starlette.websockets import WebSocketDisconnect

NS = "default"
KEY = b"0123456789abcdef0123456789abcdef"


def seed(fake_k8s, name="app", phase="Running", uid="uid-1", ports=(3000, 9090), type_="app"):
    fake_k8s.add("gryviaworkspaces", {
        "metadata": {"name": name, "uid": uid},
        "spec": {"type": type_, "image": "example/app:1", "ports": [{"port": p} for p in ports]},
        "status": {"phase": phase, "serviceName": f"{name}-workspace",
                   "ports": [{"name": f"p{p}", "port": p,
                              "url": f"https://gryvia.example.com/wsp/{NS}/{name}/{p}/"} for p in ports]},
    }, namespace=NS)


def upstream(seen):
    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.url.path.endswith("/redirect"):
            return httpx.Response(302, headers={"location": "/login"})
        return httpx.Response(200, headers={"content-type": "text/plain"}, content=b"hello")
    return httpx.MockTransport(handler)


def launch(c, port=9090, name="app"):
    r = c.post(f"/api/workspaces/{name}/ports/{port}/open")
    assert r.status_code == 200, r.text
    url = urlparse(r.json()["url"])
    assert url.scheme == "https" and url.path == f"/wsp/{NS}/{name}/{port}/"
    return url.path + "?" + url.query


def client(make_client, seen=None, **kw):
    c = make_client("workspace_ports", workspace_proxy_key=KEY, workspace_transport=upstream(seen if seen is not None else []), **kw)
    c.base_url = "https://testserver"
    return c


def test_open_needs_configuration_declared_port_and_running(make_client, fake_k8s):
    seed(fake_k8s)
    assert make_client("workspace_ports").post("/api/workspaces/app/ports/9090/open").status_code == 503
    c = client(make_client)
    assert c.post("/api/workspaces/app/ports/1234/open").status_code == 404
    assert c.post("/api/workspaces/missing/ports/9090/open").status_code == 404
    fake_k8s.store[("gryviaworkspaces", NS, "app")]["status"]["phase"] = "Paused"
    assert c.post("/api/workspaces/app/ports/9090/open").status_code == 409


def test_open_is_tenant_scoped(make_client, fake_k8s):
    seed(fake_k8s)
    c = make_client("workspace_ports", role="tenant", tenants=["alpha"], workspace_proxy_key=KEY)
    assert c.post("/api/workspaces/app/ports/9090/open").status_code == 404


def test_launch_cookie_and_proxy_strips_prefix(make_client, fake_k8s):
    seed(fake_k8s)
    seen = []
    c = client(make_client, seen)
    first = c.get(launch(c) + "&tab=1", follow_redirects=False)
    assert first.status_code == 303 and first.headers["location"] == f"/wsp/{NS}/app/9090/?tab=1"
    cookie = first.headers["set-cookie"]
    assert "gryvia_wp_9090=" in cookie and f"Path=/wsp/{NS}/app/9090/" in cookie
    assert "HttpOnly" in cookie and "Secure" in cookie and "samesite=strict" in cookie.lower()

    r = c.get(f"/wsp/{NS}/app/9090/api/x?y=1", headers={"Cookie": f"gryvia_wp_9090={c.cookies.get('gryvia_wp_9090')}; theme=dark",
                                                         "Authorization": "Bearer user-key", "Origin": "https://gryvia.example.com"})
    assert r.status_code == 200 and r.text == "hello"
    req = seen[-1]
    assert str(req.url) == f"http://app-workspace.{NS}.svc.cluster.local:9090/api/x?y=1"
    assert req.headers["cookie"] == "theme=dark"
    assert "authorization" not in req.headers
    assert req.headers["origin"] == f"http://app-workspace.{NS}.svc.cluster.local:9090"


def test_redirects_stay_under_the_port_prefix(make_client, fake_k8s):
    seed(fake_k8s)
    c = client(make_client)
    c.get(launch(c), follow_redirects=False)
    r = c.get(f"/wsp/{NS}/app/9090/redirect", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == f"/wsp/{NS}/app/9090/login"


def test_cookie_is_per_port_and_per_workspace(make_client, fake_k8s):
    seed(fake_k8s)
    seed(fake_k8s, name="other", uid="uid-2")
    seen = []
    c = client(make_client, seen)
    c.get(launch(c), follow_redirects=False)
    cookie = c.cookies.get("gryvia_wp_9090")
    # The same cookie value presented for another port or workspace is refused.
    for path, name in ((f"/wsp/{NS}/app/3000/", "gryvia_wp_3000"), (f"/wsp/{NS}/other/9090/", "gryvia_wp_9090")):
        c2 = client(make_client, seen)
        assert c2.get(path, headers={"Cookie": f"{name}={cookie}"}).status_code == 401
    # A launch token for one port does not open another.
    token = launch(c).split("gryvia_launch=")[1]
    assert c.get(f"/wsp/{NS}/app/3000/?gryvia_launch={token}", follow_redirects=False).status_code == 401
    assert not seen


def test_undeclared_paused_and_forged_are_refused(make_client, fake_k8s):
    seed(fake_k8s)
    seen = []
    c = client(make_client, seen)
    assert c.get(f"/wsp/{NS}/app/9090/").status_code == 401
    assert c.get(f"/wsp/{NS}/app/9090/?gryvia_launch=forged", follow_redirects=False).status_code == 401
    assert c.get(f"/wsp/{NS}/app/22/?gryvia_launch=x", follow_redirects=False).status_code == 401
    c.get(launch(c), follow_redirects=False)
    fake_k8s.store[("gryviaworkspaces", NS, "app")]["status"]["phase"] = "Paused"
    c2 = client(make_client, seen)
    c2.cookies = c.cookies
    assert c2.get(f"/wsp/{NS}/app/9090/").status_code == 401
    assert not seen


def test_upstream_down_is_502(make_client, fake_k8s):
    seed(fake_k8s)

    def boom(req):
        raise httpx.ConnectError("refused")
    c = make_client("workspace_ports", workspace_proxy_key=KEY, workspace_transport=httpx.MockTransport(boom))
    c.base_url = "https://testserver"
    c.get(launch(c), follow_redirects=False)
    assert c.get(f"/wsp/{NS}/app/9090/").status_code == 502


def test_missing_slash_redirects(make_client):
    r = client(make_client).get(f"/wsp/{NS}/app/9090?a=1", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == f"/wsp/{NS}/app/9090/?a=1"


def test_app_main_port_goes_through_the_workspace_proxy_without_token(make_client, fake_k8s):
    from routers import workspace_proxy as wp
    seed(fake_k8s)
    seen = []
    c = make_client("workspace_proxy", workspace_proxy_key=KEY, workspace_transport=upstream(seen))
    c.base_url = "https://testserver"
    r = c.post("/api/workspaces/app/open")
    assert r.status_code == 200
    u = urlparse(r.json()["url"])
    c.get(u.path + "?" + u.query, follow_redirects=False)
    assert c.get(f"/ws/{NS}/app/chat?x=1").status_code == 200
    assert str(seen[-1].url) == f"http://app-workspace.{NS}.svc.cluster.local:3000/chat?x=1"
    assert "authorization" not in seen[-1].headers
    assert wp.upstream_base({"spec": {"type": "app", "ports": [{"port": 11434}]}}, NS, "a").endswith(":11434")


class FakeUpstreamWS:
    def __init__(self):
        self.sent, self.closed = [], False
        self.subprotocol = None

    async def send(self, data):
        self.sent.append(data)

    def __aiter__(self):
        return self

    async def __anext__(self):
        while not self.closed:
            await asyncio.sleep(0.01)
        raise StopAsyncIteration

    async def close(self):
        self.closed = True


def test_websocket_bridge_and_refusal(make_client, fake_k8s):
    seed(fake_k8s)
    up, calls = FakeUpstreamWS(), []

    async def connect(url, headers, protocols, origin):
        calls.append((url, headers))
        return up

    c = make_client("workspace_ports", workspace_proxy_key=KEY, workspace_ws_connect=connect)
    c.base_url = "https://testserver"
    c.get(launch(c), follow_redirects=False)
    cookie = c.cookies.get("gryvia_wp_9090")
    with c.websocket_connect(f"/wsp/{NS}/app/9090/socket?a=1", headers={"cookie": f"gryvia_wp_9090={cookie}; k=v"}) as ws:
        ws.send_text("ping")
        for _ in range(100):
            if up.sent:
                break
            time.sleep(0.01)
    url, headers = calls[0]
    assert url == f"ws://app-workspace.{NS}.svc.cluster.local:9090/socket?a=1"
    assert headers["Cookie"] == "k=v" and up.sent == ["ping"]

    with pytest.raises(WebSocketDisconnect) as exc:
        with c.websocket_connect(f"/wsp/{NS}/app/3000/socket"):
            pass
    assert exc.value.code == 4401
