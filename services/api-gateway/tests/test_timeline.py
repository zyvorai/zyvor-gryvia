# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

"""Job timeline, container logs and log download, including tenant isolation through the real gateway."""
import types

import pytest
from kubernetes.client.exceptions import ApiException

from tests.conftest import FakeCore
from tests.test_oidc import env, keys  # noqa: F401  (fixtures)
from tests.test_roles import alpha, beta, gw  # noqa: F401  (fixtures)

NS = types.SimpleNamespace
T0 = "2026-01-01T00:00:00Z"


def cond(kind, status, time, reason="r", message="m"):
    return {"type": kind, "status": status, "lastTransitionTime": time, "reason": reason, "message": message}


def add_pod(core, name="train-0", ns="default", job="train", containers=None, **kw):
    pod = core.add_pod(name, namespace=ns, job=job, containers=containers, **kw)
    pod.status.conditions = []
    pod.status.init_container_statuses = []
    return pod


@pytest.fixture
def mounted(fake_k8s):
    import importlib

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from routers.common import Deps
    from tests.conftest import NoopLimiter, _allow

    def _make(status=None):
        fake_k8s.add("gryviaaijobs", {"metadata": {"name": "train"}, "spec": {}, "status": status or {}},
                     namespace="default")
        core = FakeCore()
        core._ensure()
        deps = Deps(verify_auth=_allow, k8s_custom=fake_k8s, k8s_core=core, limiter=NoopLimiter())
        app = FastAPI()
        for module in ("jobs", "timeline"):
            app.include_router(importlib.import_module(f"routers.{module}").build_router(deps))
        return TestClient(app), core

    return _make


def stages(body):
    return [e["stage"] for e in body["items"]]


def test_timeline_of_a_finished_job(mounted):
    c, core = mounted({
        "phase": "Failed", "startTime": "2026-01-01T00:05:00Z", "completionTime": "2026-01-01T01:00:00Z",
        "message": "BackoffLimitExceeded", "retries": 2,
        "conditions": [cond("NativeAdmitted", "True", "2026-01-01T00:02:00Z")],
        "idleHistory": [{"time": "2026-01-01T00:30:00Z", "action": "Warned", "message": "GPU 0%"}],
    })
    pod = add_pod(core, containers=[("main", "running", 2, None, True)])
    pod.status.conditions = [NS(type="PodScheduled", status="True", last_transition_time="2026-01-01T00:03:00Z")]
    cs = pod.status.container_statuses[0]
    cs.last_state = NS(terminated=NS(reason="OOMKilled", exit_code=137, finished_at="2026-01-01T00:20:00Z"))
    core.add_event("Job", "train", type="Warning", reason="BackoffLimitExceeded", last="2026-01-01T00:59:00Z")
    core.add_event("Pod", "train-0", type="Normal", reason="Pulled", last="2026-01-01T00:04:00Z")
    core.add_event("GryviaAIJob", "train", type="Warning", reason="IdleGPU", last="2026-01-01T00:30:00Z")
    core.add_event("Pod", "train-0", type="Warning", reason="FromAnOlderJob", last="2025-12-01T00:00:00Z")
    body = c.get("/api/jobs/train/timeline").json()
    assert stages(body) == ["submitted", "admitted", "scheduled", "started", "restarted", "idle", "event", "failed",
                            "restarted"]
    assert body["items"][0]["time"] == T0 and body["items"][-1]["time"] is None
    assert "OOMKilled (code 137)" in body["items"][4]["detail"]
    assert [e["title"] for e in body["items"] if e["stage"] == "event"] == ["BackoffLimitExceeded"]
    assert body["waiting"] is False and body["notes"] == []


def test_timeline_says_why_a_job_waits(mounted):
    c, core = mounted({"phase": "Scheduling"})
    pod = add_pod(core, phase="Pending", containers=[("main", "waiting", 0, "ImagePullBackOff", False)])
    pod.status.container_statuses[0].state.waiting.message = "not found"
    body = c.get("/api/jobs/train/timeline").json()
    assert body["waiting"] is True
    last = body["items"][-1]
    assert last["stage"] == "waiting" and "image cannot be pulled" in last["title"] and "not found" in last["detail"]


def test_timeline_of_a_rejected_job(mounted):
    c, _core = mounted({"phase": "Rejected", "conditions": [
        cond("Rejected", "True", "2026-01-01T00:00:05Z", "QuotaExceeded", "over quota")]})
    body = c.get("/api/jobs/train/timeline").json()
    assert stages(body) == ["submitted", "rejected"] and body["items"][1]["detail"] == "over quota"


def test_timeline_survives_unreadable_events_without_leaking(mounted):
    c, core = mounted({"phase": "Running"})

    def boom(*a, **kw):
        raise ApiException(status=403, reason="secret internal detail")

    core.list_namespaced_event = boom
    r = c.get("/api/jobs/train/timeline")
    assert r.status_code == 200 and r.json()["notes"] == ["Could not read Kubernetes events."]
    assert "secret" not in r.text


def test_timeline_unknown_and_invalid_job(mounted):
    c, _ = mounted()
    assert c.get("/api/jobs/nope/timeline").status_code == 404
    assert c.get("/api/jobs/Bad_Name/timeline").status_code == 422


def test_logs_pick_a_container(mounted):
    c, core = mounted()
    add_pod(core, containers=[("main", "running", 0, None, True), ("side", "running", 0, None, True)])
    core.set_log("train-0", "one\n")
    body = c.get("/api/jobs/train/logs").json()
    assert body["container"] == "main" and body["containers"] == ["main", "side"]
    assert c.get("/api/jobs/train/logs?container=side").json()["container"] == "side"
    assert core.log_calls[-1]["container"] == "side"
    assert c.get("/api/jobs/train/logs?container=other").status_code == 404
    c.get("/api/jobs/train/logs?previous=true")
    assert core.log_calls[-1]["previous"] is True


def test_logs_no_previous_instance(mounted):
    c, core = mounted()
    add_pod(core)
    core.set_log("train-0", ApiException(status=400, reason="Bad Request"))
    assert "no earlier instance" in c.get("/api/jobs/train/logs?previous=true").json()["message"]
    assert c.get("/api/jobs/train/logs/download?previous=true").status_code == 409


def test_download(mounted):
    c, core = mounted()
    add_pod(core)
    core.set_log("train-0", "a\nb\x1b[31m\nc\n")
    r = c.get("/api/jobs/train/logs/download?tail=50000")
    assert r.status_code == 200 and r.text == "a\nb[31m\nc\n"
    assert r.headers["content-disposition"] == 'attachment; filename="train-0-main.log"'
    assert r.headers["content-type"].startswith("text/plain") and r.headers["x-content-type-options"] == "nosniff"
    assert core.log_calls[-1]["tail_lines"] == 50000 and core.log_calls[-1]["limit_bytes"] == 10 * 1024 * 1024
    assert c.get("/api/jobs/train/logs/download?tail=50001").status_code == 422
    assert c.get("/api/jobs/train/logs/download?pod=missing").status_code == 404
    assert c.get("/api/jobs/train/logs/download?container=missing").status_code == 404


def test_download_says_when_the_byte_limit_cut_a_coloured_log(mounted):
    c, core = mounted()
    add_pod(core)
    line = "\x1b[31m" + "x" * 1018 + "\n"  # 1024 bytes, one of them a control character that is removed
    core.set_log("train-0", line * (10 * 1024))  # what the kubelet returns at the 10 MiB limit
    r = c.get("/api/jobs/train/logs/download?tail=50000")
    assert r.status_code == 200 and r.text.endswith("download fewer lines to get the newest ones\n")


def test_download_without_pods(mounted):
    c, _ = mounted()
    assert c.get("/api/jobs/train/logs/download").status_code == 404


# -- tenant isolation through main.py with OIDC tokens ----------------------------------------------------------

PATHS = ("timeline", "logs", "logs?pod=b-job-0", "logs?container=main", "logs/download",
         "logs/download?pod=b-job-0&container=main", "events", "pods")


@pytest.fixture
def cluster(gw, monkeypatch):  # noqa: F811
    core = FakeCore()
    add_pod(core, "a-job-0", "tenant-alpha", "a-job")
    add_pod(core, "b-job-0", "tenant-beta", "b-job")
    core.set_log("a-job-0", "alpha-output\n")
    core.set_log("b-job-0", "beta-secret\n")
    core.add_event("Pod", "b-job-0", namespace="tenant-beta", type="Warning", message="beta-secret-event")
    monkeypatch.setattr(gw.main_.deps, "k8s_core", core)
    return gw, core


@pytest.mark.parametrize("path", PATHS)
def test_tenant_cannot_read_another_tenants_job(cluster, path):
    g, core = cluster
    r = g.get(f"/api/jobs/b-job/{path}", alpha(g))
    assert r.status_code == 404 and "beta-secret" not in r.text
    assert core.log_calls == []  # nothing was even read
    assert g.get(f"/api/jobs/b-job/{path}", beta(g)).status_code == 200


@pytest.mark.parametrize("path", ("logs?pod=b-job-0", "logs/download?pod=b-job-0"))
def test_tenant_cannot_name_another_tenants_pod_through_its_own_job(cluster, path):
    g, core = cluster
    r = g.get(f"/api/jobs/a-job/{path}", alpha(g))
    assert r.status_code == 404 and "beta-secret" not in r.text and core.log_calls == []


def test_same_job_name_stays_in_the_callers_namespace(cluster):
    g, core = cluster
    g.k8s.add("gryviaaijobs", {"metadata": {"name": "a-job"}, "spec": {}}, "tenant-beta")
    add_pod(core, "beta-a-job-0", "tenant-beta", "a-job")
    core.set_log("beta-a-job-0", "beta-secret\n")
    for path in ("logs", "logs/download", "timeline"):
        r = g.get(f"/api/jobs/a-job/{path}?namespace=tenant-beta", alpha(g))
        assert r.status_code == 200 and "beta" not in r.text
    assert {c["namespace"] for c in core.log_calls} == {"tenant-alpha"}


def test_new_routes_need_a_token(cluster):
    g, core = cluster
    for path in ("timeline", "logs/download"):
        assert g.client.get(f"/api/jobs/a-job/{path}").status_code == 401
    assert core.log_calls == []
