# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

"""Console branding served with the unauthenticated auth config."""
import pytest
from kubernetes import config


@pytest.fixture
def main(monkeypatch):
    monkeypatch.setattr(config, "load_incluster_config", lambda: None)
    monkeypatch.setattr(config, "load_kube_config", lambda: None)
    import main as gateway
    return gateway


def test_default_has_no_branding(main, monkeypatch):
    monkeypatch.delenv("GRYVIA_BRAND_NAME", raising=False)
    monkeypatch.setenv("GRYVIA_BRAND_LOGO_URL", "/logo.svg")  # ignored without a name
    info = main._login_info()
    assert "branding" not in info and info["instance"]["product"] == "Gryvia"


@pytest.mark.parametrize("logo,support,expected", [
    ("data:image/svg+xml;base64,PHN2Zy8+", "mailto:help@acme.example",
     {"logoUrl": "data:image/svg+xml;base64,PHN2Zy8+", "supportUrl": "mailto:help@acme.example"}),
    ("/branding/l.svg", "https://help.acme.example",
     {"logoUrl": "/branding/l.svg", "supportUrl": "https://help.acme.example"}),
    ("//evil.example/l.svg", "javascript:alert(1)", {}),
    ("/\\evil.example/l.svg", "http://help.acme.example", {}),
    ("data:image/svg+xml,x", "", {}),
    ("https://cdn.acme.example/l.svg", "", {}),  # blocked by the console's Content-Security-Policy
    ("data:text/html;base64,eA==", "", {}),
    ("data:image/png;base64," + "A" * 70000, "", {}),
])
def test_branding_urls(main, monkeypatch, logo, support, expected):
    monkeypatch.setenv("GRYVIA_BRAND_NAME", "  Acme Compute  ")
    monkeypatch.setenv("GRYVIA_BRAND_LOGO_URL", logo)
    monkeypatch.setenv("GRYVIA_BRAND_SUPPORT_URL", support)
    info = main._login_info()
    assert info["branding"] == {"name": "Acme Compute", **expected}
    assert info["instance"]["product"] == "Acme Compute"
