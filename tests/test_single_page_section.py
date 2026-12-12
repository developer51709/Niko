"""A section that is one page answers that page and nothing else."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from webapp import app, config  # noqa: E402
from webapp.server import WEB_DIST_DIR  # noqa: E402


@pytest.fixture
def subdomains(monkeypatch):
    """Turn the switch on for one test; the module reads it per request."""
    monkeypatch.setattr(config, "SUBDOMAIN_ROUTING", True)
    return config


def _page(path: str, host: str):
    return app.test_client().get(path, base_url=f"https://{host}", headers={"Accept": "text/html"})


def test_the_status_host_serves_its_page_and_no_second_one(subdomains, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")

    assert _page("/", "status.nikobot.cc").status_code == 200

    # One page means one page: another path is the site's 404, answered as one,
    # not a 200 that renders the 404 card as if it were a page of this host.
    other = _page("/support", "status.nikobot.cc")
    assert other.status_code == 404
    assert "window.__NIKO_SHELL__=" in other.get_data(as_text=True)


def test_the_status_host_still_serves_the_files_its_page_needs(subdomains, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")

    asset = next(Path(WEB_DIST_DIR, "assets").glob("index-*.css"))
    response = app.test_client().get(f"/assets/{asset.name}", base_url="https://status.nikobot.cc")

    assert response.status_code == 200


def test_the_health_probe_answers_on_every_host(subdomains, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")

    # The docs say /health answers on every host. A mistyped subdomain is a host
    # too, and a monitor pointed at one has to get the probe, not a 404 page.
    for host in ("nikobot.cc", "status.nikobot.cc", "api.nikobot.cc", "foo.nikobot.cc"):
        response = app.test_client().get("/health", base_url=f"https://{host}")
        assert response.status_code == 200, host
        assert response.get_json()["ok"] is True, host
