# Copyright 2027 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

NS = "default"


def seed(fake_k8s):
    fake_k8s.add("gryviaaijobs", {"metadata": {"name": "train"}, "status": {
        "phase": "Failed", "startTime": "2026-02-01T10:00:00Z", "completionTime": "2026-02-01T11:00:00Z",
        "message": "secret output"}}, NS)
    fake_k8s.add("gryviaaijobs", {"metadata": {"name": "idle"}, "status": {
        "phase": "Running", "startTime": "2026-02-01T09:00:00Z", "conditions": [{
            "type": "IdleGPU", "status": "True", "reason": "IdleWarning",
            "lastTransitionTime": "2026-02-01T12:00:00Z"}]}}, NS)
    fake_k8s.add("gryviaaijobs", {"metadata": {"name": "theirs"}, "status": {
        "phase": "Running", "startTime": "2026-02-01T09:00:00Z"}}, "tenant-other")
    for tenant in ("nlp", "other"):
        fake_k8s.add("gryviabudgets", {"metadata": {"name": f"{tenant}-budget"}, "spec": {
            "scope": {"type": "tenant", "name": tenant}}, "status": {
                "alerts": [{"threshold": 80, "timestamp": "2026-02-01T08:00:00Z"}]}})


def test_off_by_default(make_client, fake_k8s, monkeypatch):
    monkeypatch.delenv("GRYVIA_NOTIFICATIONS", raising=False)
    seed(fake_k8s)
    assert make_client("notifications").get("/api/notifications").json() == {"enabled": False, "items": []}


def test_admin_list_newest_first(make_client, fake_k8s, monkeypatch):
    monkeypatch.setenv("GRYVIA_NOTIFICATIONS", "1")
    seed(fake_k8s)
    items = make_client("notifications").get("/api/notifications").json()["items"]
    assert [(i["type"], i["name"]) for i in items] == [
        ("job.idle", "idle"), ("job.failed", "train"), ("job.started", "train"), ("job.started", "idle"),
        ("budget.threshold", "other-budget"), ("budget.threshold", "nlp-budget")]
    assert "secret output" not in str(items)


def test_tenant_sees_only_its_own(make_client, fake_k8s, monkeypatch):
    monkeypatch.setenv("GRYVIA_NOTIFICATIONS", "1")
    seed(fake_k8s)
    client = make_client("notifications", role="tenant", tenants=["other"])
    items = client.get("/api/notifications").json()["items"]
    assert sorted(i["name"] for i in items) == ["other-budget", "theirs"]
