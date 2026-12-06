# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

"""GPU SKU catalog: visibility per tenant and admin-only writes."""
import pytest


def sku(name, gpu_type, rate=2.0, enabled=True):
    return {"metadata": {"name": name}, "spec": {"gpuType": gpu_type, "gpusPerUnit": 1, "hourlyRate": rate,
                                                  "currency": "USD", "enabled": enabled}}


@pytest.fixture
def seeded(fake_k8s):
    fake_k8s.add("gryviagpuskus", sku("h100", "H100", 8))
    fake_k8s.add("gryviagpuskus", sku("a100", "A100-80G", 4))
    fake_k8s.add("gryviagpuskus", sku("t4", "T4", 1, enabled=False))
    fake_k8s.add("gryviatenants", {"metadata": {"name": "alpha"}, "spec": {"allowedSkus": ["a100"]}})
    fake_k8s.add("gryviatenants", {"metadata": {"name": "beta"}, "spec": {}})


def names(resp):
    return [i["metadata"]["name"] for i in resp.json()["items"]]


def test_admin_sees_all_skus_including_disabled(make_client, seeded):
    r = make_client("catalog").get("/api/skus")
    assert r.status_code == 200
    assert names(r) == ["a100", "h100", "t4"]


def test_tenant_with_allowed_skus_sees_only_those(make_client, seeded):
    assert names(make_client("catalog", role="tenant", tenants=["alpha"]).get("/api/skus")) == ["a100"]


def test_tenant_without_allowed_skus_sees_enabled_only(make_client, seeded):
    assert names(make_client("catalog", role="tenant", tenants=["beta"]).get("/api/skus")) == ["a100", "h100"]


def test_allowed_sku_may_name_the_gpu_type(make_client, seeded, fake_k8s):
    fake_k8s.add("gryviatenants", {"metadata": {"name": "gamma"}, "spec": {"allowedSkus": ["H100"]}})
    assert names(make_client("catalog", role="tenant", tenants=["gamma"]).get("/api/skus")) == ["h100"]


def test_tenant_cannot_get_a_hidden_sku(make_client, seeded):
    c = make_client("catalog", role="tenant", tenants=["alpha"])
    assert c.get("/api/skus/a100").status_code == 200
    assert c.get("/api/skus/h100").status_code == 404
    assert c.get("/api/skus/t4").status_code == 404


def test_writes_are_admin_only(make_client, seeded, fake_k8s):
    c = make_client("catalog", role="tenant", tenants=["beta"])
    body = {"name": "x", "gpuType": "L40", "hourlyRate": 1}
    assert c.post("/api/skus", json=body).status_code == 403
    assert c.put("/api/skus/h100", json={"gpuType": "H100", "hourlyRate": 0}).status_code == 403
    assert c.delete("/api/skus/h100").status_code == 403
    assert fake_k8s.store[("gryviagpuskus", None, "h100")]["spec"]["hourlyRate"] == 8


def test_admin_create_update_delete(make_client, fake_k8s):
    c = make_client("catalog")
    r = c.post("/api/skus", json={"name": "l40-1x", "gpuType": "L40", "hourlyRate": 2.5, "description": "d"})
    assert r.status_code == 201
    assert r.json()["spec"]["hourlyRate"] == 2.5 and r.json()["spec"]["currency"] == "USD"
    assert fake_k8s.store[("gryviagpuskus", None, "l40-1x")]["kind"] == "GryviaGpuSku"
    assert c.post("/api/skus", json={"name": "l40-1x", "gpuType": "L40", "hourlyRate": 1}).status_code == 409
    r = c.put("/api/skus/l40-1x", json={"gpuType": "L40", "hourlyRate": 3, "enabled": False})
    assert r.status_code == 200 and r.json()["spec"]["hourlyRate"] == 3 and r.json()["spec"]["enabled"] is False
    assert c.put("/api/skus/nope", json={"gpuType": "L40", "hourlyRate": 3}).status_code == 404
    assert c.delete("/api/skus/l40-1x").json() == {"status": "deleted", "name": "l40-1x"}
    assert c.delete("/api/skus/l40-1x").status_code == 404


def test_put_keeps_the_fields_it_omits(make_client, fake_k8s):
    c = make_client("catalog")
    body = {"name": "h100-a", "gpuType": "H100", "hourlyRate": 8, "spotDiscount": 60, "description": "prod",
            "currency": "EUR", "gpusPerUnit": 8, "enabled": False}
    assert c.post("/api/skus", json=body).status_code == 201
    r = c.put("/api/skus/h100-a", json={"gpuType": "H100", "hourlyRate": 9})
    assert r.status_code == 200
    spec = fake_k8s.store[("gryviagpuskus", None, "h100-a")]["spec"]
    assert (spec["hourlyRate"], spec["spotDiscount"], spec["description"]) == (9, 60, "prod")
    assert (spec["currency"], spec["gpusPerUnit"], spec["enabled"]) == ("EUR", 8, False)
    # A field that is sent still changes, including back to its default.
    c.put("/api/skus/h100-a", json={"gpuType": "H100", "hourlyRate": 9, "spotDiscount": 0, "description": ""})
    spec = fake_k8s.store[("gryviagpuskus", None, "h100-a")]["spec"]
    assert spec["spotDiscount"] == 0 and spec["description"] == ""
    # gpuType and hourlyRate stay required: an incomplete body is rejected.
    assert c.put("/api/skus/h100-a", json={"spotDiscount": 10}).status_code == 422


@pytest.mark.parametrize("body", [
    {"name": "x", "gpuType": "L40", "hourlyRate": -1},
    {"name": "Bad_Name", "gpuType": "L40", "hourlyRate": 1},
    {"name": "x", "gpuType": "", "hourlyRate": 1},
    {"name": "x", "gpuType": "L40"},
    {"name": "x", "gpuType": "L40", "hourlyRate": 1, "currency": "usd"},
    {"name": "x", "gpuType": "L40", "hourlyRate": 1, "spotDiscount": 101},
    {"name": "x", "gpuType": "L40", "hourlyRate": 1, "gpusPerUnit": 0},
    {"name": "x", "gpuType": "L40", "hourlyRate": 1, "extra": 1},
])
def test_validation(make_client, body):
    assert make_client("catalog").post("/api/skus", json=body).status_code == 422


def test_vram_billing_fields(make_client, fake_k8s):
    c = make_client("catalog")
    body = {"name": "h100-vram", "gpuType": "H100", "hourlyRate": 8, "memoryGiB": 80, "billingBasis": "max"}
    r = c.post("/api/skus", json=body)
    assert r.status_code == 201
    spec = r.json()["spec"]
    assert (spec["memoryGiB"], spec["billingBasis"], spec["vramGiBHourlyRate"]) == (80, "max", 0.1)
    # An update that leaves the fields out (an older client) keeps them.
    r = c.put("/api/skus/h100-vram", json={"gpuType": "H100", "hourlyRate": 16})
    assert r.json()["spec"]["memoryGiB"] == 80 and r.json()["spec"]["vramGiBHourlyRate"] == 0.2
    # Sending null removes them.
    r = c.put("/api/skus/h100-vram", json={"gpuType": "H100", "hourlyRate": 16, "memoryGiB": None,
                                            "billingBasis": "share"})
    assert "memoryGiB" not in r.json()["spec"] and "vramGiBHourlyRate" not in r.json()["spec"]


def test_sku_without_memory_stores_no_vram_fields(make_client, fake_k8s):
    assert make_client("catalog").post("/api/skus", json={"name": "t4", "gpuType": "T4", "hourlyRate": 1}).status_code == 201
    stored = fake_k8s.store[("gryviagpuskus", None, "t4")]["spec"]
    assert "memoryGiB" not in stored and "billingBasis" not in stored


@pytest.mark.parametrize("extra", [{"billingBasis": "vram"}, {"billingBasis": "max", "memoryGiB": None},
                                   {"billingBasis": "tflops", "memoryGiB": 80}, {"memoryGiB": 0}])
def test_vram_billing_validation(make_client, fake_k8s, extra):
    body = {"name": "x", "gpuType": "H100", "hourlyRate": 8, **extra}
    assert make_client("catalog").post("/api/skus", json=body).status_code == 422


def priced_sku():
    s = sku("h100", "H100", 8)
    s["spec"]["prices"] = [{"region": "eu", "hourlyRate": 9, "currency": "EUR"},
                           {"region": "eu", "tier": "premium", "hourlyRate": 11, "currency": "EUR"},
                           {"tier": "premium", "hourlyRate": 10}]
    return s


def test_price_for_matches_the_operator_rule():
    from routers.pricing import price_for
    spec = priced_sku()["spec"]
    assert price_for(spec) == {"hourlyRate": 8.0, "currency": "USD"}
    assert price_for(spec, "us") == {"hourlyRate": 8.0, "currency": "USD"}
    assert price_for(spec, "EU") == {"hourlyRate": 9.0, "currency": "EUR", "region": "eu"}
    assert price_for(spec, "eu", "premium") == {"hourlyRate": 11.0, "currency": "EUR", "region": "eu",
                                                 "tier": "premium"}
    assert price_for(spec, "us", "premium") == {"hourlyRate": 10.0, "currency": "USD", "tier": "premium"}
    assert price_for({"hourlyRate": 3, "currency": "gbp"}) == {"hourlyRate": 3.0, "currency": "GBP"}
    assert price_for({"hourlyRate": 3, "prices": [{"hourlyRate": 1}]}, "a", "b")["hourlyRate"] == 3.0


def test_tenant_sees_its_own_effective_price_not_the_price_book(make_client, fake_k8s):
    fake_k8s.add("gryviagpuskus", priced_sku())
    fake_k8s.add("gryviatenants", {"metadata": {"name": "eu-gold"},
                                   "spec": {"billing": {"region": "eu", "tier": "premium"}}})
    fake_k8s.add("gryviatenants", {"metadata": {"name": "plain"}, "spec": {}})
    gold = make_client("catalog", role="tenant", tenants=["eu-gold"]).get("/api/skus").json()["items"][0]["spec"]
    assert gold["effectivePrice"]["hourlyRate"] == 11.0 and gold["effectivePrice"]["currency"] == "EUR"
    assert "prices" not in gold
    plain = make_client("catalog", role="tenant", tenants=["plain"]).get("/api/skus").json()["items"][0]["spec"]
    assert plain["effectivePrice"] == {"hourlyRate": 8.0, "currency": "USD"} and "prices" not in plain
    admin = make_client("catalog").get("/api/skus").json()["items"][0]["spec"]
    assert len(admin["prices"]) == 3 and "effectivePrice" not in admin
    what_if = make_client("catalog").get("/api/skus/h100?region=eu").json()["spec"]
    assert what_if["effectivePrice"]["hourlyRate"] == 9.0


def test_prices_are_validated_and_survive_a_partial_update(make_client, fake_k8s):
    c = make_client("catalog")
    body = {"name": "h", "gpuType": "H100", "hourlyRate": 8, "prices": [{"region": "eu", "hourlyRate": 9}]}
    assert c.post("/api/skus", json=body).status_code == 201
    stored = fake_k8s.store[("gryviagpuskus", None, "h")]["spec"]["prices"]
    assert stored == [{"region": "eu", "hourlyRate": 9.0}]
    assert c.put("/api/skus/h", json={"gpuType": "H100", "hourlyRate": 7}).status_code == 200
    assert fake_k8s.store[("gryviagpuskus", None, "h")]["spec"]["prices"] == stored
    for bad in ([{"hourlyRate": 1}], [{"region": "eu", "hourlyRate": -1}], [{"region": "bad region", "hourlyRate": 1}],
                [{"region": "eu", "hourlyRate": 1, "currency": "eur"}],
                [{"region": "eu", "hourlyRate": 1}, {"region": "EU", "hourlyRate": 2}]):
        assert c.post("/api/skus", json={**body, "name": "x", "prices": bad}).status_code == 422, bad
