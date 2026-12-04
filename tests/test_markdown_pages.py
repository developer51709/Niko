"""The Markdown versions of the legal pages, the command reference and llms-full."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from webapp import app  # noqa: E402
from webapp.routes import public_routes, site_routes  # noqa: E402


@pytest.fixture
def build(tmp_path, monkeypatch):
    legal = tmp_path / "legal"
    legal.mkdir()
    (legal / "privacy.md").write_text("# Privacy policy\n", encoding="utf-8")
    (legal / "data-removal.md").write_text("# Your data. Your decision.\n", encoding="utf-8")
    (tmp_path / "llms-full.txt").write_text("# Niko — full documentation\n", encoding="utf-8")
    monkeypatch.setattr(site_routes, "WEB_DIST_DIR", str(tmp_path))
    return tmp_path


def test_each_legal_page_is_served_as_markdown(build):
    client = app.test_client()

    for page in ("privacy", "data-removal"):
        response = client.get(f"/{page}.md")

        assert response.status_code == 200
        assert response.mimetype == "text/markdown"
        assert response.get_data(as_text=True).startswith("# ")


def test_an_unknown_markdown_page_is_a_404(build):
    assert app.test_client().get("/pricing.md").status_code == 404


def test_llms_full_is_served(build):
    response = app.test_client().get("/llms-full.txt")

    assert response.status_code == 200
    assert response.mimetype == "text/plain"


def test_the_command_reference_is_markdown_from_the_registry(build, monkeypatch):
    monkeypatch.setattr(public_routes, "load_json", lambda path, default=None: [
        {
            "name": "balance",
            "description": {"en": "Show your balance."},
            "category": "economy",
            "type": "hybrid",
            "aliases": ["bal"],
            "usage": "/balance [member]",
            "parameters": [
                {
                    "name": "member",
                    "description": {"en": "Whose balance to show."},
                    "required": False,
                    "type": "user",
                },
            ],
        },
    ])

    client = app.test_client()
    response = client.get("/commands.md")
    body = response.get_data(as_text=True)

    assert response.status_code == 200
    assert response.mimetype == "text/markdown"
    assert "## Economy" in body
    assert "### /balance or .balance" in body
    assert "Show your balance." in body
    assert "Parameter `member` (optional, user) — Whose balance to show." in body

    # The Markdown and JSON references read the same normalised records.
    records = client.get("/api/commands").get_json()
    assert [record["name"] for record in records] == ["balance"]
