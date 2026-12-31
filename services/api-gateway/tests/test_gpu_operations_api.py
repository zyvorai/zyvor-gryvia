"""GPU operations API authorization and validation tests."""
from types import SimpleNamespace
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from routers.gpu_operations import build_router

def make_client(role, k8s_core=None):
    app=FastAPI()
    async def auth(request: Request):
        request.state.role=role
    app.include_router(build_router(SimpleNamespace(verify_auth=auth, k8s_core=k8s_core)))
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

def test_fleet_live_admin_and_pagination():
    class Core:
        def list_node(self, limit, _continue, _request_timeout):
            assert limit == 250
            node = {"metadata": {"name": "a" if not _continue else "b"},
                    "status": {"allocatable": {"nvidia.com/gpu": "2"},
                               "conditions": [{"type": "Ready", "status": "True"}]}}
            return SimpleNamespace(items=[node], metadata=SimpleNamespace(_continue="next" if not _continue else None))

        def list_pod_for_all_namespaces(self, **kwargs):
            pod = {"metadata": {"uid": "pod-a"}, "spec": {"nodeName": "a",
                   "containers": [{"resources": {"requests": {"nvidia.com/gpu": "1"}}}]},
                   "status": {"phase": "Pending"}}
            return SimpleNamespace(items=[pod], metadata=SimpleNamespace(_continue=None))

    c = make_client("admin", Core())
    r = c.get("/api/gpu-operations/live-fleet")
    assert r.status_code == 200
    assert r.json()["result"]["allocatable"] == 4
    assert r.json()["result"]["boundRequests"] == 1
    assert r.json()["result"]["readyUncordonedUnrequested"] == 3
    assert make_client("tenant", Core()).get("/api/gpu-operations/live-fleet").status_code == 403


def test_fleet_repeated_cursor_fails_closed():
    class Core:
        def list_node(self, **kwargs):
            return SimpleNamespace(items=[], metadata=SimpleNamespace(_continue="same"))

    assert make_client("admin", Core()).get("/api/gpu-operations/live-fleet").status_code == 503


def test_fleet_forecast_api():
    c = make_client("admin")
    samples = [{"timestamp": i*60, "allocated": 2+i, "queued": i} for i in range(3)]
    r = c.post("/api/gpu-operations/fleet-forecast",
               json={"samples": samples, "capacity": 8, "horizon_seconds": 120, "reserve": 1})
    assert r.status_code == 200
    assert r.json()["result"]["additionalCapacity"] == 3
    assert c.post("/api/gpu-operations/fleet-risk", json={"samples": []}).status_code == 422
    assert make_client("tenant").post("/api/gpu-operations/fleet-forecast",
                                      json={"samples": samples, "capacity": 8}).status_code == 403
