# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

from datetime import datetime, timezone

import pytest

from routers import estimate, tenancy
from tests.test_main_endpoints import gw  # noqa: F401


@pytest.fixture(autouse=True)
def fresh_tenants():
    tenancy.clear_cache()
    yield
    tenancy.clear_cache()


@pytest.fixture(name="api")
def api_fixture(gw, monkeypatch):
    c, k, main = gw
    monkeypatch.setattr(main.deps, "k8s_custom", k)  # the routers read deps, main.py the module global
    return c, k


def sku(k, rate=2.0, gpu_type="H100", name="h100", **extra):
    k.add("gryviagpuskus", {"metadata": {"name": name}, "spec": {"gpuType": gpu_type, "hourlyRate": rate, **extra}})


def post(c, spec, **body):
    r = c.post("/api/estimate", json={"spec": spec, **body})
    assert r.status_code == 200, r.text
    return r.json()


def test_rate_times_gpus_times_timeout(api):
    c, k = api
    sku(k)
    e = post(c, {"gpus": 4, "gpuType": "h100", "timeout": "1d2h30m"})
    assert (e["price"]["status"], e["perHour"], e["timeoutSeconds"], e["total"]) == ("priced", 8.0, 95400, 212.0)


@pytest.mark.parametrize("seed", [{}, {"rate": 0}, {"enabled": False}])
def test_no_price_is_never_zero(api, seed):
    c, k = api
    if seed:
        sku(k, **{"rate": 2.0, **seed})
    e = post(c, {"gpus": 1, "gpuType": "H100", "timeout": "1h"})
    assert e["price"]["status"] == "no-price"
    assert e["perHour"] is None and e["total"] is None


def test_no_timeout_and_inference_have_no_total(api):
    c, k = api
    sku(k)
    assert post(c, {"gpus": 1, "gpuType": "H100"})["total"] is None
    e = post(c, {"gpus": 1, "gpuType": "H100", "timeout": "1h", "type": "inference"})
    assert (e["perHour"], e["total"]) == (2.0, None)


def test_billing_basis_follows_the_operator(api):
    c, k = api
    sku(k, rate=8.0, memoryGiB=80, billingBasis="max")
    spec = {"gpus": 1, "gpuType": "H100", "timeout": "1h"}
    half = {"gryvia.io/gpu-share": "0.25", "gryvia.io/gpu-memory": str(40 * 1024)}
    e = post(c, spec, annotations=half)
    assert (e["billing"]["basis"], e["billing"]["billedGpus"], e["billing"]["vramGiB"], e["total"]) == ("max", 0.5, 40.0, 4.0)
    dist = {**spec, "distributed": {"enabled": True, "nodes": 2, "gpusPerNode": 4}}
    assert post(c, dist)["billing"]["billedGpus"] == 8


def test_tenant_price_budget_and_quota_headroom(api):
    c, k = api
    sku(k, rate=2.0, prices=[{"tier": "gold", "hourlyRate": 1.0}])
    k.add("gryviatenants", {"metadata": {"name": "a"}, "spec": {"billing": {"tier": "gold"},
                                                                "quotas": {"concurrentGPUs": 3}}})
    k.add("gryviaquotas", {"metadata": {"name": "q"}, "spec": {"team": "research", "namespaces": ["tenant-a"],
                                                               "gpuQuota": {"maxGPUs": 8},
                                                               "budget": {"monthlyBudget": 100, "hardLimit": True}},
                           "status": {"budgetStatus": {"spentThisMonth": 99}}})
    k.add("gryviabudgets", {"metadata": {"name": "quiet"}, "spec": {"scope": {"type": "team", "name": "research"},
                                                                    "limits": {"costUSD": 500}}})
    k.add("gryviabudgets", {"metadata": {"name": "other"}, "spec": {"scope": {"type": "tenant", "name": "b"},
                                                                    "limits": {"costUSD": 1}}})
    k.add("gryviaaijobs", {"metadata": {"name": "r"}, "spec": {"gpus": 2}, "status": {"phase": "Running"}}, "tenant-a")
    e = post(c, {"gpus": 2, "gpuType": "H100", "timeout": "1h"}, namespace="tenant-a")
    assert e["total"] == 2.0
    budgets = {b["name"]: b for b in e["budgets"]}
    assert set(budgets) == {"q", "quiet"}
    assert (budgets["q"]["remaining"], budgets["q"]["exceeds"], budgets["q"]["hard"]) == (1.0, True, True)
    # not reported by the operator: unknown, not 0 spent
    assert (budgets["quiet"]["spent"], budgets["quiet"]["remaining"], budgets["quiet"]["exceeds"]) == (None, None, None)
    quotas = {q["kind"]: q for q in e["quotas"]}
    assert (quotas["GryviaQuota"]["headroomGpus"], quotas["GryviaQuota"]["exceeds"]) == (6, False)
    assert (quotas["GryviaTenant"]["headroomGpus"], quotas["GryviaTenant"]["exceeds"]) == (1, True)


def test_workspaces_take_no_budget(api):
    c, k = api
    sku(k)
    k.add("gryviabudgets", {"metadata": {"name": "ns"}, "spec": {"scope": {"type": "namespace", "name": "default"},
                                                                 "limits": {"costUSD": 5}},
                            "status": {"usage": {"costUSD": 1}}})
    e = post(c, {"gpus": 1, "gpuType": "H100"}, kind="workspace")
    assert (e["perHour"], e["total"], e["budgets"][0]["remainingAfter"]) == (2.0, None, None)
    assert any("do not count against budgets" in n for n in e["notes"])


def test_unreadable_catalog_is_unavailable(api, monkeypatch):
    c, k = api
    original = k.list_cluster_custom_object

    def fail(group, version, plural, **kw):
        if plural in ("gryviagpuskus", "gryviabudgets"):
            raise RuntimeError("no")
        return original(group, version, plural, **kw)

    monkeypatch.setattr(k, "list_cluster_custom_object", fail)
    e = post(c, {"gpus": 1, "gpuType": "H100", "timeout": "1h"})
    assert (e["price"]["status"], e["total"], e["budgetsAvailable"]) == ("unavailable", None, False)


def test_preflight_carries_the_estimate(api):
    c, k = api
    sku(k)
    job = {"apiVersion": "gryvia.io/v1alpha1", "kind": "GryviaAIJob", "metadata": {"name": "train"},
           "spec": {"image": "i", "gpus": 1, "gpuType": "H100", "timeout": "30m"}}
    r = c.post("/api/jobs/preflight", json=job)
    assert r.status_code == 200, r.text
    assert r.json()["estimate"]["total"] == 1.0
    assert ("gryviaaijobs", "default", "train") not in k.store


def test_expired_custom_budget_is_left_out():
    budget = {"metadata": {"name": "old"}, "spec": {"scope": {"type": "namespace", "name": "ns"},
                                                    "limits": {"costUSD": 1},
                                                    "period": {"type": "custom", "startDate": "2026-01-01",
                                                               "endDate": "2026-01-31"}}}
    at = lambda d: datetime(2026, 1, d, 12, tzinfo=timezone.utc)  # noqa: E731
    assert estimate.budget_rows([budget], [], "ns", None, None, at(31))
    assert not estimate.budget_rows([budget], [], "ns", None, None, datetime(2026, 3, 1, tzinfo=timezone.utc))
