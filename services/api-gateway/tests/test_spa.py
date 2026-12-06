# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

"""The gateway serves the dashboard itself (no nginx): index fallback, asset caching, headers, no path traversal, and
the API's JSON 404s kept."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spa import CSP, mount_spa


@pytest.fixture
def client(tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html>shell</html>")
    (tmp_path / "assets" / "app.js").write_text("console.log(1)")
    (tmp_path / "favicon.svg").write_text("<svg/>")
    secret = tmp_path.parent / "secret.txt"
    secret.write_text("nope")
    app = FastAPI()

    @app.get("/api/ping")
    def ping():
        return {"ok": True}

    @app.get("/")
    def root():  # the gateway's own JSON root, which must not hide the dashboard
        return {"status": "healthy"}

    @app.get("/health")
    def health():
        return {"status": "ok"}

    assert mount_spa(app, str(tmp_path)) is True
    return TestClient(app)


def test_root_and_client_routes_get_the_shell(client):
    for path in ("/", "/jobs", "/jobs/abc/logs"):
        r = client.get(path)
        assert r.status_code == 200 and "shell" in r.text, path
        assert r.headers["cache-control"] == "no-cache"


def test_assets_are_served_and_cached(client):
    r = client.get("/assets/app.js")
    assert r.status_code == 200 and r.text == "console.log(1)"
    assert "immutable" in r.headers["cache-control"]
    assert client.get("/favicon.svg").status_code == 200


def test_security_headers_on_every_dashboard_response(client):
    for path in ("/", "/assets/app.js"):
        h = client.get(path).headers
        assert h["content-security-policy"] == CSP
        assert h["x-frame-options"] == "SAMEORIGIN" and h["x-content-type-options"] == "nosniff"


def test_api_routes_win_and_api_misses_stay_json_404(client):
    assert client.get("/api/ping").json() == {"ok": True}
    assert client.get("/health").json() == {"status": "ok"}
    for path in ("/api/nope", "/api", "/ws/team/ws1/", "/metrics"):
        r = client.get(path)
        assert r.status_code == 404 and r.json() == {"detail": "Not Found"}, path


def test_no_path_traversal(client):
    for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/assets/../../secret.txt"):
        r = client.get(path)
        assert "nope" not in r.text, path


def test_head_works(client):
    assert client.head("/").status_code == 200


def test_nothing_is_mounted_without_a_dashboard(tmp_path):
    app = FastAPI()
    assert mount_spa(app, str(tmp_path)) is False
    assert TestClient(app).get("/").status_code == 404
