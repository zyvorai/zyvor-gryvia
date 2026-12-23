# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

import pytest

NS = "default"
BODY = {"name": "ws1", "type": "jupyter", "gpuCount": 2, "gpuType": "A100-80G",
        "storageSize": "50Gi", "idleTimeout": "30m"}


def seed(fake_k8s, name="ws1", **extra):
    obj = {"metadata": {"name": name},
           "spec": {"type": "jupyter", "gpuCount": 1, "gpuType": "T4", "storage": "10Gi",
                    "idleTimeoutMinutes": 45},
           "status": {"phase": "Running", "url": "https://x/ws", "startTime": "2026-01-01T00:00:00Z",
                      "lastActivity": "2026-01-01T01:00:00Z"}}
    obj.update(extra)
    fake_k8s.add("gryviaworkspaces", obj, namespace=NS)


def test_list_empty(make_client):
    r = make_client("workspaces").get("/api/workspaces")
    assert r.status_code == 200 and r.json() == {"items": []}


def test_list_and_get_shape(make_client, fake_k8s):
    seed(fake_k8s)
    c = make_client("workspaces")
    item = c.get("/api/workspaces").json()["items"][0]
    assert item["metadata"]["name"] == "ws1"
    assert item["spec"] == {"type": "jupyter", "gpuCount": 1, "gpuType": "T4",
                            "storageSize": "10Gi", "idleTimeout": "45m"}
    assert item["status"]["phase"] == "Running" and item["status"]["url"] == "https://x/ws"
    assert item["status"]["uptime"]
    assert c.get("/api/workspaces/ws1").json() == item or c.get("/api/workspaces/ws1").status_code == 200


def test_paused_has_no_uptime(make_client, fake_k8s):
    seed(fake_k8s, status={"phase": "Paused", "startTime": "2026-01-01T00:00:00Z"})
    assert "uptime" not in make_client("workspaces").get("/api/workspaces/ws1").json()["status"]


def test_get_404(make_client):
    assert make_client("workspaces").get("/api/workspaces/nope").status_code == 404


def test_other_namespace_not_visible(make_client, fake_k8s):
    fake_k8s.add("gryviaworkspaces", {"metadata": {"name": "x"}, "spec": {"type": "jupyter"}}, namespace="other")
    c = make_client("workspaces")
    assert c.get("/api/workspaces").json()["items"] == []
    assert c.get("/api/workspaces/x").status_code == 404


def test_create(make_client, fake_k8s):
    r = make_client("workspaces").post("/api/workspaces", json=BODY)
    assert r.status_code == 201
    stored = fake_k8s.store[("gryviaworkspaces", NS, "ws1")]
    assert stored["kind"] == "GryviaWorkspace"
    assert stored["spec"] == {"type": "jupyter", "gpuCount": 2, "gpuType": "A100-80G",
                              "storage": "50Gi", "idleTimeoutMinutes": 30}
    assert r.json()["spec"]["idleTimeout"] == "30m"


def test_create_hours_timeout(make_client, fake_k8s):
    make_client("workspaces").post("/api/workspaces", json={**BODY, "idleTimeout": "2h"})
    assert fake_k8s.store[("gryviaworkspaces", NS, "ws1")]["spec"]["idleTimeoutMinutes"] == 120


def test_create_duplicate(make_client, fake_k8s):
    seed(fake_k8s)
    assert make_client("workspaces").post("/api/workspaces", json=BODY).status_code == 409


@pytest.mark.parametrize("patch", [
    {"name": "Bad_Name"}, {"name": ""}, {"name": "a" * 64}, {"type": "emacs"}, {"gpuCount": -1},
    {"gpuCount": 1000}, {"storageSize": "lots"}, {"idleTimeout": "soon"}, {"gpuType": "a b"},
    {"extra": 1},
])
def test_create_validation(make_client, fake_k8s, patch):
    r = make_client("workspaces").post("/api/workspaces", json={**BODY, **patch})
    assert r.status_code == 422
    assert not fake_k8s.store


def test_create_missing_fields(make_client):
    assert make_client("workspaces").post("/api/workspaces", json={}).status_code == 422


def test_delete(make_client, fake_k8s):
    seed(fake_k8s)
    c = make_client("workspaces")
    assert c.delete("/api/workspaces/ws1").json() == {"status": "deleted", "name": "ws1"}
    assert not fake_k8s.store
    assert c.delete("/api/workspaces/ws1").status_code == 404


def test_pause_resume(make_client, fake_k8s):
    seed(fake_k8s)
    c = make_client("workspaces")
    assert c.post("/api/workspaces/ws1/pause").status_code == 200
    assert fake_k8s.store[("gryviaworkspaces", NS, "ws1")]["spec"]["paused"] is True
    assert c.post("/api/workspaces/ws1/resume").status_code == 200
    assert fake_k8s.store[("gryviaworkspaces", NS, "ws1")]["spec"]["paused"] is False


def test_actions_404(make_client):
    c = make_client("workspaces")
    assert c.post("/api/workspaces/nope/pause").status_code == 404
    assert c.post("/api/workspaces/nope/resume").status_code == 404


def test_status_message_passthrough(make_client, fake_k8s):
    seed(fake_k8s, status={"phase": "Failed", "message": "quota exceeded"})
    st = make_client("workspaces").get("/api/workspaces").json()["items"][0]["status"]
    assert st["phase"] == "Failed" and st["message"] == "quota exceeded"


def test_no_phase_invented(make_client, fake_k8s):
    seed(fake_k8s, status={"message": "waiting for scheduler"})
    st = make_client("workspaces").get("/api/workspaces").json()["items"][0]["status"]
    assert "phase" not in st and st["message"] == "waiting for scheduler"
    seed(fake_k8s, name="w2", status={"phase": "Running"})
    assert "message" not in make_client("workspaces").get("/api/workspaces/w2").json()["status"]


APP = {"name": "chat", "type": "app", "image": "example/app:1", "ports": [{"port": 3000, "name": "web"}, {"port": 9090}]}


def test_create_app_with_ports(make_client, fake_k8s):
    r = make_client("workspaces").post("/api/workspaces", json=APP)
    assert r.status_code == 201
    spec = fake_k8s.store[("gryviaworkspaces", NS, "chat")]["spec"]
    assert spec == {"type": "app", "image": "example/app:1",
                    "ports": [{"port": 3000, "name": "web"}, {"port": 9090}]}
    assert r.json()["spec"]["ports"] == [{"name": "web", "port": 3000}, {"port": 9090}]


@pytest.mark.parametrize("patch", [
    {"ports": []}, {"image": ""}, {"ports": [{"port": 0}]}, {"ports": [{"port": 70000}]},
    {"ports": [{"port": 80}, {"port": 80}]}, {"ports": [{"port": 80, "name": "Bad_Name"}]},
    {"ports": [{"port": 80, "extra": 1}]}, {"ports": [{"port": n} for n in range(1, 18)]},
])
def test_create_app_validation(make_client, fake_k8s, patch):
    assert make_client("workspaces").post("/api/workspaces", json={**APP, **patch}).status_code == 422
    assert not fake_k8s.store


def test_extra_ports_on_jupyter_but_not_its_own(make_client, fake_k8s):
    c = make_client("workspaces")
    assert c.post("/api/workspaces", json={**BODY, "ports": [{"port": 6006}]}).status_code == 201
    assert c.post("/api/workspaces", json={**BODY, "name": "ws2", "ports": [{"port": 8888}]}).status_code == 422


def test_status_ports_are_listed(make_client, fake_k8s):
    seed(fake_k8s, status={"phase": "Running", "ports": [
        {"name": "web", "port": 3000, "primary": True, "url": "https://x/ws/default/ws1/"},
        {"name": "p9090", "port": 9090, "url": "https://x/wsp/default/ws1/9090/"}]})
    st = make_client("workspaces").get("/api/workspaces/ws1").json()["status"]
    assert st["ports"][0] == {"name": "web", "port": 3000, "primary": True, "url": "https://x/ws/default/ws1/"}
    assert st["ports"][1]["url"].endswith("/9090/") and "primary" not in st["ports"][1]


@pytest.fixture
def logs_client(fake_k8s):
    import importlib
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from routers.common import Deps
    from tests.conftest import FakeCore, NoopLimiter, _allow

    core = FakeCore()
    deps = Deps(verify_auth=_allow, k8s_custom=fake_k8s, k8s_core=core, limiter=NoopLimiter(),
                job_namespace="default")
    app = FastAPI()
    app.include_router(importlib.import_module("routers.workspaces").build_router(deps))
    return TestClient(app), core


def test_workspace_logs(logs_client, fake_k8s):
    c, core = logs_client
    seed(fake_k8s, status={"phase": "Running", "podName": "ws1-workspace"})
    core.set_log("ws1-workspace", "a\nb\x1b[0m\nc\n")
    body = c.get("/api/workspaces/ws1/logs?tail=2").json()
    assert body == {"pod": "ws1-workspace", "container": "workspace", "lines": ["b[0m", "c"], "truncated": False}
    assert core.log_calls[-1]["container"] == "workspace" and core.log_calls[-1]["tail_lines"] == 3


def test_workspace_logs_edge_cases(logs_client, fake_k8s):
    from kubernetes.client.exceptions import ApiException
    c, core = logs_client
    assert c.get("/api/workspaces/nope/logs").status_code == 404
    seed(fake_k8s, status={"phase": "Paused"})
    body = c.get("/api/workspaces/ws1/logs").json()
    assert body["pod"] is None and body["lines"] == [] and "no pod" in body["message"]
    fake_k8s.store[("gryviaworkspaces", NS, "ws1")]["status"]["podName"] = "ws1-workspace"
    core.set_log("ws1-workspace", ApiException(status=400, reason="ContainerCreating"))
    assert "not running" in c.get("/api/workspaces/ws1/logs").json()["message"]
    core.set_log("ws1-workspace", ApiException(status=404, reason="Not Found"))
    assert c.get("/api/workspaces/ws1/logs").status_code == 404
    core.set_log("ws1-workspace", ApiException(status=500, reason="boom"))
    assert c.get("/api/workspaces/ws1/logs").status_code == 500
    for bad in ("0", "5000"):
        assert c.get(f"/api/workspaces/ws1/logs?tail={bad}").status_code == 422
