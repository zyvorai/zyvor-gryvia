"""GPU operations API authorization and validation tests."""
from types import SimpleNamespace
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from routers.gpu_operations import build_router

def make_client(role):
    app=FastAPI()
    async def auth(request: Request):
        request.state.role=role
    app.include_router(build_router(SimpleNamespace(verify_auth=auth)))
    return TestClient(app)

def test_admin_operations():
    c=make_client("admin")
    assert c.get("/api/gpu-operations/capabilities").status_code==200
    r=c.post("/api/gpu-operations/quote",json={"seconds":1800,"devices":2,"hourly_rate":"0.4"})
    assert r.status_code==200
    assert r.json()["result"]=="0.400000"
    assert r.json()["mode"]=="advisory"

def test_tenant_denied():
    c=make_client("tenant")
    assert c.get("/api/gpu-operations/capabilities").status_code==403
    assert c.post("/api/gpu-operations/doctor",json={"sample":{}}).status_code==403

def test_invalid_and_bounded():
    c=make_client("admin")
    assert c.post("/api/gpu-operations/unknown",json={}).status_code==404
    assert c.post("/api/gpu-operations/quote",json={"seconds":-1,"devices":2,"hourly_rate":"1"}).status_code==422
    assert c.post("/api/gpu-operations/inventory",json={"nodes":[{}]*257}).status_code==422
    assert c.post("/api/gpu-operations/doctor",content=b"x"*131073).status_code==413
