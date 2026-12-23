# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

"""Monthly commitments: the tenant API and the shortfall on invoice estimates."""
from datetime import datetime, timezone

from test_billing_ledger import ledger_on, seed, usage  # noqa: F401 - ledger_on is a fixture
from test_invoices import add, rec


def tenant(fake_k8s, name, minimum=None, start="2026-03", end=None, currency="USD"):
    spec = {}
    if minimum is not None:
        spec["billing"] = {"commitment": {"monthlyMinimum": minimum, "currency": currency, "startPeriod": start,
                                          **({"endPeriod": end} if end else {})}}
    fake_k8s.add("gryviatenants", {"metadata": {"name": name}, "spec": spec})


def test_shortfall_is_added_and_overage_is_not(make_client, fake_k8s):
    tenant(fake_k8s, "small", 100)
    tenant(fake_k8s, "big", 5)
    tenant(fake_k8s, "idle", 50.5)
    tenant(fake_k8s, "plain")
    add(fake_k8s, rec("s", "small", cost=30.25), "small")
    add(fake_k8s, rec("b", "big", cost=30), "big")
    add(fake_k8s, rec("p", "plain", cost=1), "plain")
    c = make_client("invoices")
    items = {i["tenant"]: i for i in c.get("/api/invoices?month=2026-03").json()["items"]}
    small = items["small"]
    assert small["subtotal"] == 100.0
    assert small["commitment"] == {"minimum": 100.0, "usage": 30.25, "shortfall": 69.75}
    assert small["lines"][-1] == {"sku": "commitment-shortfall", "gpuType": "", "jobs": 0, "gpuHours": 0.0,
                                  "rate": 0.0, "amount": 69.75, "currency": "USD"}
    assert items["big"]["subtotal"] == 30.0 and len(items["big"]["lines"]) == 1
    assert items["big"]["commitment"]["shortfall"] == 0.0
    assert items["idle"]["subtotal"] == 50.5
    assert [ln["sku"] for ln in items["idle"]["lines"]] == ["commitment-shortfall"]
    assert "commitment" not in items["plain"]
    csv = c.get("/api/invoices/small/2026-03?format=csv").text
    assert "commitment-shortfall" in csv and "TOTAL" in csv


def test_only_covered_past_or_current_months(make_client, fake_k8s):
    tenant(fake_k8s, "t", 10, start="2026-02", end="2026-03")
    tenant(fake_k8s, "open", 10, start="2026-01")
    c = make_client("invoices")
    for month, names in (("2026-01", ["open"]), ("2026-02", ["open", "t"]), ("2026-04", ["open"])):
        assert [i["tenant"] for i in c.get(f"/api/invoices?month={month}").json()["items"]] == names
    future = f"{datetime.now(timezone.utc).year + 1}-01"
    assert c.get(f"/api/invoices?month={future}").json()["items"] == []


def test_other_currency_is_reported_not_added(make_client, fake_k8s):
    tenant(fake_k8s, "t", 100, currency="EUR")
    add(fake_k8s, rec("x", "t", cost=8), "t")
    inv = make_client("invoices").get("/api/invoices/t/2026-03").json()
    assert inv["subtotal"] == 8.0 and inv["currency"] == "USD" and len(inv["lines"]) == 1
    assert inv["commitment"]["notApplied"]


def test_tenant_users_see_only_their_own_commitment(make_client, fake_k8s):
    tenant(fake_k8s, "alpha", 10)
    tenant(fake_k8s, "beta", 10)
    c = make_client("invoices", role="tenant", tenants=["alpha"])
    assert [i["tenant"] for i in c.get("/api/invoices?month=2026-03").json()["items"]] == ["alpha"]
    assert c.get("/api/invoices/beta/2026-03").status_code == 404


def test_commitment_api(make_client, fake_k8s):
    tenant(fake_k8s, "alpha")
    c = make_client("tenants")
    body = {"monthlyMinimum": 500, "startPeriod": "2026-05", "endPeriod": "2027-04"}
    r = c.put("/api/tenants/alpha/commitment", json=body)
    assert r.status_code == 200 and r.json()["spec"]["commitment"]["currency"] == "USD"
    r = c.put("/api/tenants/alpha/commitment", json={"monthlyMinimum": 600, "startPeriod": "2026-06"})
    assert r.json()["spec"]["commitment"].get("endPeriod") is None
    for bad in ({**body, "monthlyMinimum": 0}, {**body, "endPeriod": "2026-04"}, {**body, "startPeriod": "May"},
                {**body, "currency": "usd"}, {**body, "extra": 1}):
        assert c.put("/api/tenants/alpha/commitment", json=bad).status_code == 422, bad
    assert c.put("/api/tenants/none/commitment", json=body).status_code == 404
    assert "commitment" not in c.delete("/api/tenants/alpha/commitment").json()["spec"]
    tenant_user = make_client("tenants", role="tenant", tenants=["alpha"])
    assert tenant_user.put("/api/tenants/alpha/commitment", json=body).status_code == 403


def test_finalize_freezes_the_shortfall(make_client, fake_k8s, ledger_on):  # noqa: F811
    tenant(fake_k8s, "acme", 100, start="2026-09")
    seed(fake_k8s, "acme", [usage("a", "acme", 12.5)])
    c = make_client("invoices")
    inv = c.post("/api/invoices/acme/2026-09/finalize").json()
    assert inv["subtotal"] == 100.0 and inv["commitment"] == {"minimum": 100.0, "usage": 12.5, "shortfall": 87.5}
    assert [(ln["sku"], ln["amount"]) for ln in inv["lines"]] == [("h100", 12.5), ("commitment-shortfall", 87.5)]
    spec = fake_k8s.store[("gryviainvoices", None, inv["invoice"])]["spec"]
    assert spec["subtotal"] == "100.00" and spec["ledger"]["entries"] == 1
    assert spec["commitment"] == {"minimum": "100.00", "usage": "12.50", "shortfall": "87.50"}
    # a later change of the commitment does not touch the frozen invoice
    tenant_obj = fake_k8s.store[("gryviatenants", None, "acme")]
    tenant_obj["spec"]["billing"]["commitment"]["monthlyMinimum"] = 999
    assert c.get("/api/invoices/acme/2026-09").json()["subtotal"] == 100.0


def test_finalize_a_month_without_usage(make_client, fake_k8s, ledger_on):  # noqa: F811
    tenant(fake_k8s, "idle", 40, start="2026-09")
    inv = make_client("invoices").post("/api/invoices/idle/2026-09/finalize").json()
    assert inv["subtotal"] == 40.0 and inv["jobs"] == 0 and inv["ledger"] == {"entries": 0}
    assert make_client("invoices").post("/api/invoices/idle/2026-08/finalize").status_code == 404


def test_finalize_refuses_unfinished_month_and_other_currency(make_client, fake_k8s, ledger_on):  # noqa: F811
    now = datetime.now(timezone.utc)
    tenant(fake_k8s, "acme", 100, start="2026-01", currency="EUR")
    seed(fake_k8s, "acme", [usage("a", "acme", 12.5)])
    c = make_client("invoices")
    assert "has not ended" in c.post(f"/api/invoices/acme/{now:%Y-%m}/finalize").json()["detail"]
    r = c.post("/api/invoices/acme/2026-09/finalize")
    assert r.status_code == 409 and "EUR" in r.json()["detail"]


def test_pricing_api(make_client, fake_k8s):
    tenant(fake_k8s, "alpha")
    c = make_client("tenants")
    r = c.put("/api/tenants/alpha/pricing", json={"region": "eu-west", "tier": "premium"})
    assert r.status_code == 200 and r.json()["spec"]["region"] == "eu-west" and r.json()["spec"]["tier"] == "premium"
    r = c.put("/api/tenants/alpha/pricing", json={"region": "us-east"})  # tier left out clears it
    assert r.json()["spec"]["region"] == "us-east" and "tier" not in r.json()["spec"]
    for bad in ({"region": "no spaces"}, {"tier": ""}, {"zone": "x"}):
        assert c.put("/api/tenants/alpha/pricing", json=bad).status_code == 422, bad
    assert c.put("/api/tenants/none/pricing", json={"region": "x"}).status_code == 404
    assert make_client("tenants", role="tenant", tenants=["alpha"]).put(
        "/api/tenants/alpha/pricing", json={"tier": "free"}).status_code == 403
