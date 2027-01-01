# Copyright 2027 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

"""GET /api/metrics/history: queries stay scoped to the caller, and missing data stays missing."""
import types

from fastapi import FastAPI
from fastapi.testclient import TestClient

from conftest import FakeCore, NoopLimiter, _stub_auth
from routers import history
from routers.common import Deps


def prom(*series, calls=None):
    """A range fetch answering with (labels, {step index: value}) series on the requested grid."""
    async def fetch(query, start, end, step):
        if calls is not None:
            calls.append(query)
        return [{"metric": labels, "values": [[start + i * step, str(v)] for i, v in values.items()]}
                for labels, values in series]
    return fetch


def client(fake_k8s, fetch=None, role="admin", tenants=(), core=None):
    deps = Deps(verify_auth=_stub_auth(role, tenants), k8s_custom=fake_k8s, k8s_core=core or FakeCore(),
                limiter=NoopLimiter(), job_namespace="default", prom_range_fetch=fetch)
    app = FastAPI()
    app.include_router(history.build_router(deps))
    return TestClient(app)


def get(c, **params):
    return c.get("/api/metrics/history", params=params).json()


def test_missing_steps_are_null_not_zero(fake_k8s):
    body = get(client(fake_k8s, prom(({}, {0: 0, 2: 55.5, 3: "NaN", 4: 140}))), metric="utilization", range="1h")
    values = [p["v"] for p in body["series"][0]["points"]]
    assert body["available"] and body["step"] == 60 and len(values) == 61
    assert values[:5] == [0, None, 55.5, None, None]  # a real zero stays; NaN and 140 % are not samples
    assert set(values[5:]) == {None}
    assert body["to"] - body["from"] == 3600_000


def test_no_data_says_why(fake_k8s):
    for metric, word in (("utilization", "dcgm"), ("queue", "quota operator"), ("spend", "usage records")):
        body = get(client(fake_k8s, prom()), metric=metric)
        assert body["available"] is False and body["series"] == [] and word in body["reason"]
    assert "no Prometheus" in get(client(fake_k8s), metric="queue")["reason"]

    async def boom(*_):
        raise RuntimeError("http://prometheus.internal:9090 refused")
    body = get(client(fake_k8s, boom), metric="memory")
    assert body["available"] is False and "prometheus.internal" not in body["reason"]


def test_node_history_is_per_gpu_and_admin_only(fake_k8s):
    calls = []
    fetch = prom(({"gpu": "10"}, {0: 1}), ({"gpu": "2"}, {0: 2}), calls=calls)
    body = get(client(fake_k8s, fetch), metric="memory", node="gpu-node-1.example")
    assert [s["name"] for s in body["series"]] == ["GPU 2", "GPU 10"]
    assert 'Hostname="gpu-node-1.example"' in calls[0] and "DCGM_FI_DEV_FB_FREE" in calls[0]
    r = client(fake_k8s, fetch, role="tenant", tenants=["alpha"]).get(
        "/api/metrics/history", params={"metric": "memory", "node": "gpu-node-1"})
    assert r.status_code == 403


def test_bad_requests(fake_k8s):
    c = client(fake_k8s, prom())
    for params in ({"metric": "power"}, {"metric": "queue", "range": "2y"}, {"metric": "queue", "node": "n"},
                   {"metric": "utilization", "node": 'n"}'}, {"metric": "utilization", "node": "n", "job": "j"}):
        assert c.get("/api/metrics/history", params=params).status_code in (400, 422), params


def test_tenant_queries_are_scoped(fake_k8s):
    fake_k8s.add("gryviaquotas", {"metadata": {"name": "a"}, "spec": {"team": "vision", "namespaces": ["tenant-alpha"]}})
    fake_k8s.add("gryviaquotas", {"metadata": {"name": "b"}, "spec": {"team": "other", "namespaces": ["tenant-beta"]}})
    calls = []
    c = client(fake_k8s, prom(({"currency": "USD"}, {0: 3}), calls=calls), role="tenant", tenants=["alpha"])
    for metric in ("utilization", "queue", "spend"):
        assert get(c, metric=metric)["available"]
    assert "tenant\\\\-alpha" in calls[0] and "exported_namespace" in calls[0]
    assert 'team=~"vision"' in calls[1] and "other" not in calls[1]
    assert 'tenant=~"alpha"' in calls[2]


def test_tenant_without_a_quota_or_tenant_sees_nothing(fake_k8s):
    calls = []
    c = client(fake_k8s, prom(({}, {0: 1}), calls=calls), role="tenant")
    assert get(c, metric="queue")["available"] is False
    assert get(c, metric="spend")["available"] is False
    assert calls == []


def _job(fake_k8s, created="2000-01-01T00:00:00Z"):
    fake_k8s.add("gryviaaijobs", {"metadata": {"name": "train", "creationTimestamp": created}, "spec": {}},
                 namespace="default")


def test_job_history_uses_only_that_jobs_pods(fake_k8s):
    _job(fake_k8s)
    core = FakeCore()
    core.add_pod("train-0", job="train")
    core.add_pod("train-extra-0", job="train-extra")
    calls = []
    body = get(client(fake_k8s, prom(({}, {0: 7}), calls=calls), core=core), metric="utilization", job="train")
    assert body["series"][0]["name"] == "This job"
    assert 'pod=~"train\\\\-0"' in calls[0] and "extra" not in calls[0]


def test_job_without_pods_or_unknown_job(fake_k8s):
    _job(fake_k8s)
    c = client(fake_k8s, prom(({}, {0: 7})), core=FakeCore())
    assert "no pods" in get(c, metric="utilization", job="train")["reason"]
    assert c.get("/api/metrics/history", params={"metric": "utilization", "job": "nope"}).status_code == 404


def test_samples_before_the_job_existed_are_dropped(fake_k8s):
    _job(fake_k8s, created="2999-01-01T00:00:00Z")
    core = types.SimpleNamespace(list_namespaced_pod=lambda *a, **k: types.SimpleNamespace(
        items=[types.SimpleNamespace(metadata=types.SimpleNamespace(name="train-0"))]))
    body = get(client(fake_k8s, prom(({}, {0: 7})), core=core), metric="utilization", job="train")
    assert body["available"] is False
