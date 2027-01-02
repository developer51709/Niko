"""A blank ``SESSION_SECRET`` shows the configuration screen after sign-in.

Flask cannot sign a session cookie without a secret, so a deployment that ships
``SESSION_SECRET=""`` used to complete the OAuth round trip and then raise while
saving the session — a 500 for a visitor who had just authorised the app.  The
callback now answers with a configuration error that names the variable, while
the signed-out site keeps working.
"""

import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from webapp import app, config  # noqa: E402
from webapp.routes import auth_routes  # noqa: E402


def _completed_discord_sign_in(monkeypatch):
    """Make the callback's Discord half succeed without a network call."""
    monkeypatch.setattr(
        auth_routes, "_decode_oauth_state",
        lambda value: {"n": "/dashboard", "r": "", "h": "niko.example"},
    )
    monkeypatch.setattr(
        auth_routes, "discord_request",
        lambda *args, **kwargs: SimpleNamespace(
            ok=True,
            json=lambda: {
                "access_token": "access-token",
                "refresh_token": "refresh-token",
                "expires_in": 604800,
                "scope": "identify guilds",
            },
        ),
    )
    monkeypatch.setattr(
        auth_routes, "discord_get",
        lambda *args, **kwargs: {"id": "42", "username": "tester", "global_name": "Tester"},
    )


def test_a_blank_session_secret_shows_the_configuration_screen_after_sign_in(monkeypatch):
    monkeypatch.setattr(config, "SESSION_SECRET", "")
    _completed_discord_sign_in(monkeypatch)
    client = app.test_client()

    response = client.get("/auth/callback?code=abc&state=returned")
    body = response.get_data(as_text=True)

    assert response.status_code == 503
    assert "Configuration required" in body
    # The screen has to say what an administrator must change.
    assert "SESSION_SECRET" in body

    # No session was written: there is no key to sign one with.
    with client.session_transaction() as session:
        assert "user" not in session


def test_a_configured_secret_keeps_the_completed_sign_in(monkeypatch):
    monkeypatch.setattr(config, "SESSION_SECRET", "a-real-secret")
    _completed_discord_sign_in(monkeypatch)
    client = app.test_client()

    response = client.get("/auth/callback?code=abc&state=returned")

    assert response.status_code == 302
    assert "Configuration required" not in response.get_data(as_text=True)
    with client.session_transaction() as session:
        assert session["user"]["id"] == "42"
        assert session["access_token"] == "access-token"
        # The sign-in already carries the CSRF token, so the first page load
        # never has to mint it while other requests are in flight.
        assert session["csrf_token"]


def test_a_signed_out_visitor_still_gets_the_site(monkeypatch):
    monkeypatch.setattr(config, "SESSION_SECRET", "")

    response = app.test_client().get("/")

    assert response.status_code == 200
    assert "Configuration required" not in response.get_data(as_text=True)
