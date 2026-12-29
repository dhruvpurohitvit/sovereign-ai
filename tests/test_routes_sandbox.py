"""The sandbox page's headers."""

import re

import pytest
from fastapi.testclient import TestClient

from backend import api, routes_sandbox

SOURCE = routes_sandbox.PAGE.parents[1] / "public" / "sandbox.html"


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(routes_sandbox, "PAGE", SOURCE)  # the same file as in the build, which tests cannot expect


@pytest.fixture
def anonymous():
    return TestClient(api.app)


def test_only_the_sandbox_page_may_be_framed(anonymous):
    page = anonymous.get("/sandbox.html")
    policy = re.search(r'Content-Security-Policy" content="([^"]*)"', page.text)[1]
    assert policy.startswith("default-src 'none'; script-src 'sha256-")
    assert page.headers["content-security-policy"] == f"{policy}; frame-ancestors 'self'; sandbox allow-scripts"
    assert page.headers["x-frame-options"] == "SAMEORIGIN"
    assert page.headers["cache-control"] == "no-cache"
    assert page.headers["x-content-type-options"] == "nosniff"
    assert page.headers["referrer-policy"] == "no-referrer"
    for path in ("/", "/api/health", "/index.html"):
        other = anonymous.get(path)
        assert other.headers["x-frame-options"] == "DENY" and "content-security-policy" not in other.headers, path


def test_a_missing_page_is_not_replaced_by_the_app(anonymous, monkeypatch, tmp_path):
    monkeypatch.setattr(routes_sandbox, "PAGE", tmp_path / "sandbox.html")
    assert anonymous.get("/sandbox.html").status_code == 404
