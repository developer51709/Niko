"""The honeypot: probes are recorded and answered with a 404, never with files."""

import itertools
import logging
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from webapp import app, honeypot, security  # noqa: E402
from webapp import config as webapp_config  # noqa: E402
from webapp.honeypot import easter_eggs, nyancat  # noqa: E402
from webapp.routes import security_decoy_routes as decoys  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_security_store(tmp_path, monkeypatch):
    """Keep the decoy tests off the deployment's MongoDB and shared data dir."""
    monkeypatch.setattr(webapp_config, "DATA_DIR", str(tmp_path))
    monkeypatch.delenv("MONGODB_URL", raising=False)
    security.reset()
    yield
    security.reset()


def test_every_watched_path_answers_a_plain_404():
    client = app.test_client()
    for path in honeypot.paths():
        response = client.get(path)
        assert response.status_code == 404, path
        if path.startswith(("/api/", "/v1/")):
            # The API's own shape, so the watched paths are not the only API
            # misses answering something else.
            assert response.mimetype == "application/json", path
            assert response.get_json()["code"] == "NOT_FOUND", path
        else:
            assert response.get_data() == b"Not Found\n", path
            assert response.mimetype == "text/plain", path
        # The ``/api/`` decoys also pass the app-wide API cache hook, which
        # appends ``max-age=0`` to the same no-store header.
        assert response.headers["Cache-Control"].startswith("no-store"), path
        assert response.headers["X-Robots-Tag"] == "noindex, nofollow", path


def test_the_honeypot_serves_no_decoy_files():
    """Whatever a scanner asks for, it never gets file-shaped content back."""
    client = app.test_client()
    for path in honeypot.paths():
        response = client.get(path)
        assert response.content_type.startswith(("text/plain", "application/json")), path
        assert len(response.get_data()) < 256, path
    assert not hasattr(honeypot, "body_for")


def test_no_path_shadows_a_real_route_or_a_shipped_file():
    rules = {rule.rule: rule.endpoint for rule in app.url_map.iter_rules()}
    for path in honeypot.paths():
        assert rules[path].startswith("decoy_probe_"), path
    for prefix in honeypot.prefixes():
        assert rules[f"{prefix}<path:name>"].startswith("decoy_probe_"), prefix
    assert decoys.DECOY_COUNT == len(honeypot.paths()) + len(honeypot.prefixes())


#: Every path the December 2026 crawler asked for, with the query string it
#: carried removed (Flask routes on the path alone).  This is the list the
#: honeypot was expanded from, kept here so the next crawl can be compared with
#: what is already watched instead of rediscovering it in production logs.
CRAWLER_LOG_PATHS = (
    "/.aws/config",
    "/.aws/credentials",
    "/.boto",
    "/.config/gcloud/credentials.db",
    "/.drone.yml",
    "/.github/workflows/main.yml",
    "/.kube/config",
    "/.s3cfg",
    "/.woodpecker.yml",
    "/_api/v2/database",
    "/_cat/health",
    "/_cat/indices",
    "/_cluster/health",
    "/_debugbar/open",
    "/_nodes",
    "/_redis",
    "/_search",
    "/admin/nova",
    "/api/actuator",
    "/api/actuator/env",
    "/api/docker/config",
    "/api/download",
    "/api/download/file",
    "/api/gql",
    "/api/graphql",
    "/api/json",
    "/api/mongo",
    "/api/openapi.json",
    "/api/phpinfo.php",
    "/api/redis",
    "/api/swagger-ui.html",
    "/api/swagger.json",
    "/api/v1/.env",
    "/api/v1/download",
    "/api/v1/openapi.json",
    "/aws/credentials",
    "/azureprofile.json",
    "/buildspec.yml",
    "/computer/(master)/script",
    "/computeMetadata/v1/",
    "/config/aws.json",
    "/config/kubeconfig",
    "/credentials/store/system/domain/_/",
    "/elasticsearch/_cluster/health",
    "/es/_cluster/health",
    "/firebase-adminsdk.json",
    "/gcloud/credentials.json",
    "/google-services.json",
    "/horizon",
    "/horizon/dashboard",
    "/jenkins",
    "/jenkins/api/json",
    "/jenkins/login",
    "/jenkins/script",
    "/kubeconfig",
    "/latest/meta-data/",
    "/latest/meta-data/iam/security-credentials/",
    "/livewire/livewire.js.map",
    "/log-viewer",
    "/log-viewer/logs",
    "/manage",
    "/metadata/instance",
    "/mongo",
    "/mongodb",
    "/nova",
    "/pulse",
    "/redis",
    "/redis/info",
    "/redis/keys",
    "/script",
    "/service-account.json",
    "/storage/logs/laravel.log",
    "/telescope",
    "/telescope/requests",
    "/vendor/laravel/telescope",
    "/view/all/newJob",
    "/wp-admin/admin-ajax.php",
    "/wp-content/plugins/backup-backup/includes/backup-heart.php",
    "/wp-content/plugins/blueimp-jquery-file-upload/server/php/index.php",
    "/wp-content/plugins/contact-form-7-db/img/upload.php",
    "/wp-content/plugins/formcraft/file-upload/server/content/upload.php",
    "/wp-json/bricks/v1/render_element",
)


def test_every_path_from_the_crawler_log_is_watched():
    for path in CRAWLER_LOG_PATHS:
        assert honeypot.matches(path), path


def test_a_guessed_file_in_a_wordpress_tree_is_a_probe():
    """The crawler's ``pentest_proof_...php`` name changes every run."""
    client = app.test_client()
    headers = {"X-Forwarded-For": "203.0.113.90"}
    for path in (
        "/wp-content/uploads/pentest_proof_a5b3da.php",
        "/wp-content/uploads/kaswara/fonts/pentest_proof_a5b3da.php",
        "/wp-content/plugins/formcraft/file-upload/server/content/files/pentest_proof_a5b3da.php",
        "/wp-includes/wlwmanifest.xml",
        "/wp-json/wp/v2/users",
    ):
        assert honeypot.matches(path), path
        response = client.get(path, headers=headers)
        assert response.status_code == 404, path
        assert response.get_data() == b"Not Found\n", path
        assert response.mimetype == "text/plain", path

    # Each guess is counted for the address, which is what the autoban reads.
    snapshot = security.snapshot()
    assert snapshot["totals"]["hits"] == 5
    assert snapshot["hits"][0]["ip"] == "203.0.113.90"


def test_a_probe_is_recorded_under_its_address():
    client = app.test_client()
    response = client.get(
        "/." + "env", headers={"X-Forwarded-For": "203.0.113.77"}
    )
    assert response.status_code == 404

    snapshot = security.snapshot()
    assert snapshot["error"] is None
    assert snapshot["totals"]["hits"] == 1
    assert snapshot["totals"]["addresses"] == 1
    hit = snapshot["hits"][0]
    assert hit["ip"] == "203.0.113.77"
    assert hit["last_path"] == "/." + "env"


def test_autoban_still_blocks_a_scanner_after_the_threshold():
    security.update_settings({
        "enabled": True,
        "threshold": 2,
        "window_seconds": 300,
        "cooldown_seconds": 600,
    })
    client = app.test_client()
    # A public address: documentation ranges are never bannable.
    headers = {"X-Forwarded-For": "8.8.8.8"}

    assert client.get("/." + "env", headers=headers).status_code == 404
    assert client.get("/dump.sql", headers=headers).status_code == 404

    assert security.is_banned("8.8.8.8")
    blocked = client.get("/api/config", headers=headers)
    assert blocked.status_code == 403
    assert blocked.get_json()["code"] == "IP_BANNED"


def test_a_probe_burst_is_collapsed_into_one_log_line(caplog):
    decoys._log_throttle.clear()
    client = app.test_client()
    with caplog.at_level(logging.INFO, logger="Honeypot"):
        for path in ("/." + "env", "/.aws/credentials", "/.npmrc"):
            client.get(path, headers={"X-Forwarded-For": "203.0.113.78"})
    lines = [record for record in caplog.records if record.name == "Honeypot"]
    assert len(lines) == 1
    assert "203.0.113.78" in lines[0].getMessage()
    decoys._log_throttle.clear()


def test_a_404_probe_does_not_look_like_a_honeypot_find():
    """The response is the same shape an ordinary miss has."""
    decoy = app.test_client().get("/." + "env")
    unknown = app.test_client().get("/definitely-not-a-real-path")
    assert decoy.status_code == 404
    assert unknown.status_code == 404
    assert decoy.mimetype == "text/plain"


def test_the_fake_service_hosts_play_a_terminal_animation(monkeypatch):
    monkeypatch.setattr(easter_eggs, "FRAME_DELAY", 0.0)
    monkeypatch.setattr(nyancat, "FRAME_DELAY", 0.0)
    client = app.test_client()
    for host, marker in (
        ("db.nikobot.cc", "nyan"),
        ("read.db.nikobot.cc", "nyan"),
        ("cache.nikobot.cc", "nyan"),
        ("vault.nikobot.cc", "Never gonna"),
        ("queue.nikobot.cc", "Never gonna"),
    ):
        response = client.get(
            "/api/overview", headers={"X-Forwarded-Host": host}
        )
        assert response.status_code == 200, host
        assert response.mimetype == "text/plain", host
        # ``no-transform`` has to survive the global /api/ no-store hook.
        assert "no-transform" in response.headers["Cache-Control"], host
        body = response.get_data(as_text=True)
        assert "\x1b[" in body, host
        assert marker.lower() in body.lower(), host
        assert "decoy host" in body, host
        assert "https://github.com/developer51709/Niko" in body


def test_only_the_fake_service_hosts_are_animated(monkeypatch):
    monkeypatch.setattr(easter_eggs, "FRAME_DELAY", 0.0)
    client = app.test_client()
    for host in ("nikobot.cc", "www.nikobot.cc", "dash.nikobot.cc"):
        body = client.get("/", headers={"X-Forwarded-Host": host}).get_data(
            as_text=True
        )
        assert "\x1b[?25l" not in body, host
    head = client.head("/", headers={"X-Forwarded-Host": "vault.nikobot.cc"})
    assert head.status_code == 200
    assert head.get_data() == b""


def test_the_nyan_host_introduces_itself_and_streams_until_ctrl_c(monkeypatch):
    monkeypatch.setattr(nyancat, "INTRO_DELAY", 0.0)
    monkeypatch.setattr(easter_eggs, "FRAME_DELAY", 0.0)
    client = app.test_client()
    # Even a probe path on the fun host plays the animation: this host has no
    # other purpose, and the path is not one the site serves.
    response = client.get(
        "/" + ".env",
        headers={"X-Forwarded-Host": "nyan.nikobot.cc"},
        buffered=False,
    )
    assert response.status_code == 200
    assert response.mimetype == "text/plain"
    chunks = [
        chunk.decode("utf-8", "replace")
        for chunk in itertools.islice(response.response, 12)
    ]
    response.close()
    # Closing the request (what Ctrl+C does to the connection) ends the
    # generator and frees its stream slot.
    assert decoys._egg_streams == 0
    body = "".join(chunks)
    assert "N Y A N   C A T" in body
    assert "press Ctrl+C to stop" in body
    assert "klange/nyancat" in body
    # Ctrl+C disconnects before any closing frame, so never hide the cursor.
    assert "\x1b[?25l" not in body
    for word in ("decoy", "credential", "honeypot", "POSTGRES_URL"):
        assert word not in body, word

    # The fun host never ends the animation on its own.
    endless = list(
        itertools.islice(
            easter_eggs.frames("nyan", "nyan.nikobot.cc", decoy=False), 150
        )
    )
    assert len(endless) == 150


def test_the_nyan_egg_is_the_vendored_klange_animation():
    assert len(nyancat.FRAMES) == 12
    for frame in nyancat.FRAMES:
        assert len(frame) == 64
        assert all(len(row) == 64 for row in frame)
        assert set("".join(frame)) <= set(nyancat.COLORS)

    rendered = nyancat._render(0, 7)
    assert rendered.startswith("\x1b[H")
    assert rendered.count("\n") == 23
    assert "\x1b[48;5;17m" in rendered
    assert "You have nyaned for 7 seconds!" in rendered


def test_the_decoy_animations_are_finite_and_restore_the_cursor():
    for kind in ("nyan", "rickroll"):
        frames = list(easter_eggs.frames(kind, "db.nikobot.cc"))
        if kind == "nyan":
            # clear + the twelve-frame loop for a while + the closing card
            assert len(frames) == nyancat.FRAME_COUNT + 2
        else:
            assert len(frames) == easter_eggs.FRAME_COUNT[kind] + 1
        assert all(isinstance(delay, float) for delay, _ in frames)
        assert "\x1b[?25l" in frames[0][1]
        assert "\x1b[?25h" in frames[-1][1]
        assert "db.nikobot.cc" in frames[-1][1]
        # The closing card no longer claims there are fake credential files.
        assert "generated" not in frames[-1][1]


def test_real_routes_keep_their_normal_responses():
    client = app.test_client()
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.mimetype == "application/json"
    shell = client.get("/dashboard")
    assert shell.status_code == 200
    assert shell.mimetype == "text/html"
    unknown = client.get("/api/definitely-not-a-route")
    assert unknown.status_code == 404


def test_security_txt_is_machine_readable_and_points_reports_at_the_team():
    response = app.test_client().get("/.well-known/security.txt")
    body = response.get_data(as_text=True)
    assert response.status_code == 200
    assert response.mimetype == "text/plain"
    assert "Contact: https://nikobot.cc/discord" in body
    assert "Contact: https://github.com/developer51709/Niko/security/advisories/new" in body
    assert "Expires: 2027-12-31T23:59:59.000Z" in body
    assert "Preferred-Languages: en" in body
