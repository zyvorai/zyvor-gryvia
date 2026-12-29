# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

from datetime import datetime, timezone

import pytest

from routers.burndown import burndown, period_bounds


def at(month, day, hour=0):
    return datetime(2026, month, day, hour, tzinfo=timezone.utc)


def budget(period="monthly", limits=None, usage=True, scope=("namespace", "ml")):
    return {"metadata": {"name": "b"},
            "spec": {"scope": {"type": scope[0], "name": scope[1]}, "period": {"type": period},
                     "limits": limits or {"costUSD": 100}},
            "status": {"usage": {}} if usage else {}}


def rec(start, end, cost, ns="ml", currency="USD"):
    return {"metadata": {"name": "r", "namespace": ns},
            "spec": {"start": start, "end": end, "cost": cost, "gpuHours": cost / 2, "currency": currency}}


def test_actual_is_prorated_and_forecast_is_linear():
    records = [rec("2026-08-31T00:00:00Z", "2026-09-02T00:00:00Z", 20),   # half inside September
               rec("2026-09-05T00:00:00Z", "2026-09-05T02:00:00Z", 50),
               rec("2026-09-05T00:00:00Z", "2026-09-05T02:00:00Z", 999, ns="other")]
    out = burndown(budget(), records, (["ml"], ""), now=at(9, 11))
    assert out["available"] and out["spent"] == 60
    assert [p["remaining"] for p in out["points"]][:3] == [100, 90, 90]
    assert len(out["points"]) == 11
    f = out["forecast"]
    assert f["projected"] == 180 and f["points"][-1]["remaining"] == -80
    assert f["exhaustedAt"].startswith("2026-09-17T16:00")


def test_no_forecast_in_the_first_day_and_gpu_hours_limit():
    out = burndown(budget(limits={"gpuHours": 10}), [rec("2026-09-01T00:00:00Z", None, 4)], (["ml"], ""),
                   now=at(9, 1, 6))
    assert (out["unit"], out["spent"], out["forecast"]) == ("GPU-h", 2.0, None)


@pytest.mark.parametrize("b,records,reason", [
    (budget(usage=False), [], "not reported"),
    (budget(), [rec("2026-09-02T00:00:00Z", None, 1, currency="EUR")], "other than USD"),
    (budget(limits={"maxConcurrentJobs": 1}), [], "no cost or GPU-hour limit"),
])
def test_unavailable_is_said_not_drawn(b, records, reason):
    out = burndown(b, records, (["ml"], ""), now=at(9, 11))
    assert not out["available"] and out["points"] == [] and reason in out["reason"]


def test_periods_match_the_operator():
    assert period_bounds({"type": "weekly"}, at(9, 16, 5)) == (at(9, 13), at(9, 20))  # Sunday start
    assert period_bounds({"type": "quarterly"}, at(11, 2)) == (at(10, 1), datetime(2027, 1, 1, tzinfo=timezone.utc))
    assert period_bounds({"type": "custom", "startDate": "2026-09-01", "endDate": "2026-09-02"},
                         at(9, 1)) == (at(9, 1), at(9, 3))


def test_route_scoping_and_unreported_budget(make_client, fake_k8s):
    fake_k8s.add("gryviabudgets", budget(usage=False, scope=("team", "alpha")))
    admin = make_client("budgets")
    item = admin.get("/api/budgets").json()["items"][0]
    assert (item["reported"], item["state"]) == (False, "unknown")
    assert admin.get("/api/budgets/b/burndown").json()["available"] is False
    assert make_client("budgets", role="tenant", tenants=["beta"]).get("/api/budgets/b/burndown").status_code == 404
    assert make_client("budgets", role="tenant", tenants=["alpha"]).get("/api/budgets/b/burndown").status_code == 200
