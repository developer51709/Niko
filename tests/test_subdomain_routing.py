"""Section subdomains: ``dash.example.com/staff`` is ``/dashboard/staff``."""

import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from webapp import app, config  # noqa: E402


@pytest.fixture
def subdomains(monkeypatch):
    """Turn the switch on for one test; the module reads it per request."""
    monkeypatch.setattr(config, "SUBDOMAIN_ROUTING", True)
    return config


def _shell(client, path: str, base_url: str = "https://dash.nikobot.cc"):
    return client.get(path, base_url=base_url, headers={"Accept": "text/html"})


def _web_source(*parts: str) -> str:
    return (Path(__file__).resolve().parents[1] / "web" / "src" / Path(*parts)).read_text(encoding="utf-8")


def test_the_api_host_serves_the_versioned_developer_api(subdomains, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")
    client = app.test_client()

    # The path the docs advertise reaches the API route instead of the site's
    # 404 page. Without a key the route itself answers 401.
    response = client.get(
        "/v1/economy/leaderboard", base_url="https://api.nikobot.cc"
    )
    assert response.status_code == 401
    assert response.is_json

    # The apex form is the same endpoint on the same host.
    apex_form = client.get(
        "/api/v1/economy/leaderboard", base_url="https://api.nikobot.cc"
    )
    assert apex_form.status_code == 401

    # Site pages stay on the site's own host. The shell says the host is the
    # API's, which is what keeps the client from booting the page the path
    # names — ``/dashboard`` here used to render the real dashboard.
    page = client.get(
        "/dashboard", base_url="https://api.nikobot.cc", headers={"Accept": "text/html"}
    )
    assert page.status_code == 404
    state = json.loads(page.get_data(as_text=True).split("window.__NIKO_SHELL__=", 1)[1].split("</script>", 1)[0])
    assert state["api"] is True
    assert state["site"] == "https://nikobot.cc"
    assert "prefix" not in state


def test_the_api_host_root_answers_with_its_own_page(subdomains, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")

    response = app.test_client().get("/", base_url="https://api.nikobot.cc", headers={"Accept": "text/html"})

    # The root is the host's index, not a missing page: it answers 200 and the
    # client shows what the host serves instead of the home page.
    assert response.status_code == 200
    state = json.loads(response.get_data(as_text=True).split("window.__NIKO_SHELL__=", 1)[1].split("</script>", 1)[0])
    assert state["api"] is True


def test_every_path_the_api_page_lists_answers_on_the_api_host(subdomains, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")

    # The page promises these paths, so each has to answer as JSON on that host.
    # A row the host does not serve is a dead link on the page that lists it.
    source = _web_source("pages", "ApiHostPage.tsx")
    listed = re.findall(r'\{ path: "([^"]+)"', source)
    assert listed, "the API page should list the paths it serves"
    # The leaderboard needs a key, which the row has to say.
    assert 'path: "/v1/economy/leaderboard", key: true' in source

    client = app.test_client()
    for path in listed:
        response = client.get(path, base_url="https://api.nikobot.cc")
        assert response.status_code != 404, path
        assert response.is_json, path


def test_the_health_probe_answers_on_the_api_host(subdomains):
    response = app.test_client().get("/health", base_url="https://api.nikobot.cc")

    assert response.status_code == 200
    assert response.get_json()["ok"] is True


def test_the_api_host_head_is_its_own(subdomains, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")

    body = app.test_client().get("/", base_url="https://api.nikobot.cc", headers={"Accept": "text/html"}).get_data(as_text=True)

    # It is an API, not the site: a title of its own, and nothing that names the
    # site as this address or asks a crawler to index it.
    assert "<title>Niko developer API</title>" in body
    assert '<meta name="robots" content="noindex, nofollow" />' in body
    assert 'rel="canonical"' not in body
    assert "og:url" not in body
    assert 'rel="manifest"' not in body


def test_the_api_host_does_not_serve_the_site_document(subdomains, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")

    # The static file is the whole site. Serving it here would boot the website
    # on the API's address, whatever path the shell would have shown.
    response = app.test_client().get(
        "/index.html", base_url="https://api.nikobot.cc", headers={"Accept": "text/html"}
    )

    assert response.status_code == 404
    state = json.loads(response.get_data(as_text=True).split("window.__NIKO_SHELL__=", 1)[1].split("</script>", 1)[0])
    assert state["api"] is True


def test_the_client_shows_the_api_page_before_any_site_page():
    # The shell flag only helps if the client reads it first: every page of the
    # site is decided after this one branch. The host gets its own page, not the
    # 404 the site shows for a path it does not have.
    app_source = _web_source("App.tsx")

    api_branch = app_source.index('if (apiHost()) pageContent = <ApiHostPage />;')
    assert api_branch < app_source.index('if (unknownHost())')
    assert api_branch < app_source.index('pageContent = <HomePage />;')
    assert "NotFoundPage variant=\"api\"" not in app_source


def test_the_openapi_document_is_served_on_both_prefixes(subdomains, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")
    client = app.test_client()

    on_host = client.get("/v1/openapi.json", base_url="https://api.nikobot.cc")
    assert on_host.status_code == 200
    assert on_host.is_json
    document = on_host.get_json()
    assert document["openapi"] == "3.1.0"
    assert "/v1/economy/leaderboard" in document["paths"]
    assert {entry["url"] for entry in document["servers"]} == {
        "https://api.nikobot.cc",
        "https://nikobot.cc/api",
    }

    on_apex = client.get("/api/v1/openapi.json")
    assert on_apex.status_code == 200
    assert on_apex.get_json()["paths"] == document["paths"]


def test_the_openapi_document_names_the_scope_of_every_endpoint(subdomains, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")
    document = app.test_client().get("/v1/openapi.json", base_url="https://api.nikobot.cc").get_json()

    assert document["components"]["securitySchemes"]["bearerAuth"]["scheme"] == "bearer"
    for path, operations in document["paths"].items():
        for method, operation in operations.items():
            assert method in {"get", "put", "post", "delete"}
            assert "`" in operation["description"], path
            assert "401" in operation["responses"], path


def test_the_api_host_is_served_not_treated_as_an_unknown_subdomain(subdomains, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")

    assert subdomains.is_api_host("api.nikobot.cc") is True
    assert subdomains.is_api_host("nikobot.cc") is False
    assert subdomains.unknown_subdomain("api.nikobot.cc") is False
    assert subdomains.unknown_subdomain("foo.nikobot.cc") is True


def test_the_tickets_view_opens_transcripts_on_the_main_domain():
    # Transcripts are pages of the site, not of the dashboard, so on `dash.` the
    # link has to leave the section host. The API sends an apex path and the
    # client's siteHref turns that into the site's own origin.
    settings = _web_source("components", "dashboard", "SettingsViews.tsx")

    assert 'href={siteHref(transcript.url)}' in settings
    assert 'href={transcript.url}' not in settings
    router = _web_source("router.ts")
    # siteHref is what strips the section label: an apex path becomes absolute
    # against the site's own host, while the section's own subtree stays short.
    assert "return `${window.location.protocol}//${apexHost()}${path}`;" in router


def test_dashboard_links_to_site_pages_leave_the_section_host():
    # Every dashboard link to a page that only exists on the main site goes
    # through siteHref, including the copied and embedded URLs, which are made
    # absolute against the site rather than against the dashboard's own host.
    applications = _web_source("components", "dashboard", "StaffApplicationsView.tsx")
    assert 'href={siteHref(`/apply/${guildId}`)}' in applications
    assert "new URL(siteHref(`/apply/${guildId}/${application.id}`), window.location.origin).href" in applications
    assert "`${window.location.origin}/apply/" not in applications

    views = _web_source("components", "dashboard", "DashboardViews.tsx")
    assert "new URL(siteHref(`/discord?ref=${userId}`), window.location.origin).href" in views
    assert "`${window.location.origin}/discord" not in views

    staff = _web_source("pages", "StaffDashboardPage.tsx")
    assert "new URL(siteHref(`/staff/${staff.profile.id}/card.svg`), window.location.origin).href" in staff
    assert "new URL(siteHref(`/team/${staff.profile.handle || staff.profile.id}`), window.location.origin).href" in staff
    assert "`${window.location.origin}/staff/" not in staff
    assert "`${window.location.origin}/team/" not in staff


def test_no_dashboard_link_is_written_against_the_apex():
    # A root-relative href resolves against whatever host renders the dashboard,
    # so a site page written this way silently points at `dash.`. Nothing in the
    # dashboard may link to an apex path without siteHref.
    root = Path(__file__).resolve().parents[1]
    sources = list((root / "web" / "src" / "components" / "dashboard").glob("*.tsx"))
    sources += [root / "web" / "src" / "pages" / "DashboardPage.tsx", root / "web" / "src" / "pages" / "StaffDashboardPage.tsx"]
    site_pages = "apply|appeals|billing|changelog|commands|community|discord|docs|donate|help|leaderboard|levels|privacy|report|staff|status|support|team|terms|transcript"
    offenders = []
    for path in sources:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r'href=\{?["\'`]/(' + site_pages + r')[/"\'`?#]', line):
                offenders.append(f"{path.name}:{number}")
    assert offenders == []


def test_the_site_navigation_links_a_section_on_its_own_host():
    # The header sends the visitor to the section host, so the address bar shows
    # the short form instead of the long path that only redirects there.
    header = _web_source("components", "PublicHeader.tsx")

    assert "const remote = sectionOrigin(link.path);" in header
    assert 'href={remote ? `${remote}/` : siteHref(link.path)}' in header
    assert "window.location.assign(`${remote}/`)" in header


def test_the_site_chrome_leaves_a_section_host_for_the_site():
    # The status host serves one page, so every link around it is the site's.
    # A root-relative href would land back on this host, where the path is not
    # a page at all.
    assert 'href={siteHref("/")}' in _web_source("components", "Brand.tsx")
    assert "href={siteHref(policy.path)}" in _web_source("components", "Footer.tsx")
    assert 'href={siteHref("/discord")}' in _web_source("components", "SupportLink.tsx")
    assert 'href={siteHref("/support")}' in _web_source("pages", "StatusPage.tsx")


def test_the_switch_is_off_unless_it_is_set(monkeypatch):
    monkeypatch.setattr(config, "SUBDOMAIN_ROUTING", False)
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")

    assert config.subdomain_prefix("dash.nikobot.cc") == ""
    # Nothing is shared across hosts while the feature is off.
    assert config.session_cookie_domain() == ""


def test_the_dashboard_label_maps_to_the_dashboard_path(subdomains):
    assert subdomains.subdomain_prefix("dash.nikobot.cc") == "/dashboard"


def test_only_the_first_label_selects_a_section(subdomains):
    # A wildcard certificate and one DNS record cover every deployment host.
    assert subdomains.subdomain_prefix("dash.staging.nikobot.cc") == "/dashboard"
    assert subdomains.subdomain_prefix("DASH.nikobot.cc:443") == "/dashboard"


def test_the_apex_and_unknown_hosts_keep_the_normal_site(subdomains):
    assert subdomains.subdomain_prefix("nikobot.cc") == ""
    assert subdomains.subdomain_prefix("www.nikobot.cc") == ""
    assert subdomains.subdomain_prefix("localhost:5000") == ""
    assert subdomains.subdomain_prefix("beta.nikobot.cc") == ""
    assert subdomains.subdomain_prefix(None) == ""


def test_a_section_host_tells_the_shell_which_path_it_stands_in_for(subdomains):
    body = _shell(app.test_client(), "/staff").get_data(as_text=True)

    # The client applies this prefix to the path it reads; without it `/staff`
    # would be the home page.
    assert 'window.__NIKO_SHELL__={"build":' in body
    assert '"prefix": "/dashboard"' in body
    # Metadata describes the dashboard page, not the home page, and points at
    # the apex form of the same page.
    assert "https://nikobot.cc/dashboard/staff" in body


def test_a_proxied_section_host_is_read_from_the_forwarded_name(subdomains):
    # A reverse proxy may keep the internal address in Host and forward the
    # public one beside it.
    response = app.test_client().get(
        "/staff",
        base_url="http://127.0.0.1:5000",
        headers={"Accept": "text/html", "X-Forwarded-Host": "dash.nikobot.cc"},
    )

    assert '"prefix": "/dashboard"' in response.get_data(as_text=True)


def test_the_apex_shell_carries_no_prefix(subdomains):
    response = _shell(app.test_client(), "/staff", base_url="https://nikobot.cc")
    body = response.get_data(as_text=True)

    assert response.status_code == 200
    # The build id is always there; the path prefix is what only a section host
    # needs, and adding it here would shorten the apex's own links.
    assert "__NIKO_SHELL__" in body
    assert '"prefix"' not in body


def test_the_long_form_on_a_section_host_lands_on_the_short_one(subdomains):
    client = app.test_client()

    response = client.get("/dashboard/staff", base_url="https://dash.nikobot.cc")
    assert response.status_code == 301
    assert response.headers["Location"] == "/staff"

    # The dashboard root is the subdomain's own root.
    response = client.get("/dashboard", base_url="https://dash.nikobot.cc")
    assert response.status_code == 301
    assert response.headers["Location"] == "/"

    # A query string survives the hop.
    response = client.get("/dashboard/staff?tab=email", base_url="https://dash.nikobot.cc")
    assert response.headers["Location"] == "/staff?tab=email"


def test_the_long_form_on_the_apex_is_not_redirected(subdomains):
    response = app.test_client().get("/dashboard/staff", base_url="https://nikobot.cc")

    assert response.status_code == 200


def test_the_api_is_served_unchanged_on_a_section_host(subdomains):
    response = app.test_client().get("/api/health", base_url="https://dash.nikobot.cc")

    # Nothing under /api/ is a page, so no host may rewrite or redirect it.
    assert response.status_code == 200
    assert response.get_json()["ok"] is True


def test_the_canonical_origin_decides_the_shared_domain(subdomains, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc/")

    # The cookie belongs to the whole domain so both the apex and `dash.` see
    # the same session.
    assert subdomains.session_cookie_domain() == ".nikobot.cc"


@pytest.mark.parametrize("public_url", ["", "https://localhost:5000", "http://127.0.0.1:5000"])
def test_a_host_without_a_domain_shares_nothing(subdomains, monkeypatch, public_url):
    monkeypatch.setenv("PUBLIC_URL", public_url)

    assert subdomains.session_cookie_domain() == ""


def test_a_section_host_carries_the_shared_cookie(subdomains, monkeypatch):
    monkeypatch.setitem(app.config, "SESSION_COOKIE_DOMAIN", ".nikobot.cc")

    response = app.test_client().get(
        "/auth/logout",
        base_url="https://dash.nikobot.cc",
        headers={"Accept": "text/html"},
    )

    cookies = response.headers.getlist("Set-Cookie")
    # A session cookie set while the visitor is on the subdomain must belong to
    # the domain, or signing in there would not be seen on the apex. Werkzeug
    # writes it without the leading dot that ``.domain`` implies.
    written = [header for header in cookies if header.startswith(f"{app.config['SESSION_COOKIE_NAME']}=")]
    assert written
    assert all("Domain=nikobot.cc" in header for header in written)


def test_every_section_is_known_by_the_origin_that_serves_it(subdomains, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc/")

    assert subdomains.section_origins() == {
        "/dashboard": "https://dash.nikobot.cc",
        "/status": "https://status.nikobot.cc",
        "/gift": "https://gift.nikobot.cc",
        "/partner": "https://partner.nikobot.cc",
    }


@pytest.mark.parametrize("public_url", ["", "not-a-url"])
def test_a_site_that_cannot_name_itself_names_no_sections(subdomains, monkeypatch, public_url):
    monkeypatch.setenv("PUBLIC_URL", public_url)

    # An unknown origin (or a bare host) leaves every section link relative.
    assert subdomains.section_origins() == {}


def test_a_port_on_the_site_survives_the_section_origin(subdomains, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "http://localhost:5000")

    assert subdomains.section_origins() == {
        "/dashboard": "http://dash.localhost:5000",
        "/status": "http://status.localhost:5000",
        "/gift": "http://gift.localhost:5000",
        "/partner": "http://partner.localhost:5000",
    }


def test_the_apex_shell_says_where_each_section_lives(subdomains, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")

    body = _shell(app.test_client(), "/", base_url="https://nikobot.cc").get_data(as_text=True)

    # The apex keeps its own paths, but its links to a section have to reach the
    # section host, or they would land on the long form.
    assert '"sections": {"/dashboard": "https://dash.nikobot.cc", "/status": "https://status.nikobot.cc", "/gift": "https://gift.nikobot.cc", "/partner": "https://partner.nikobot.cc"}' in body


def test_the_status_host_serves_the_status_page_from_its_root(subdomains, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")

    response = _shell(app.test_client(), "/", base_url="https://status.nikobot.cc")
    body = response.get_data(as_text=True)

    assert response.status_code == 200
    # The short path is the status page, and its metadata points at the apex
    # form of the same page.
    assert '"prefix": "/status"' in body
    assert "https://nikobot.cc/status" in body


def test_the_long_form_of_the_status_page_lands_on_the_short_one(subdomains, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")

    response = app.test_client().get("/status", base_url="https://status.nikobot.cc")

    assert response.status_code == 301
    assert response.headers["Location"] == "/"


def test_the_shell_names_no_sections_without_the_switch(monkeypatch):
    monkeypatch.setattr(config, "SUBDOMAIN_ROUTING", False)
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")

    body = _shell(app.test_client(), "/", base_url="https://nikobot.cc").get_data(as_text=True)

    assert '"sections"' not in body


def _redirect_uri_param(response) -> str:
    location = response.headers["Location"]
    assert location.startswith("https://discord.com/oauth2/authorize?")
    return parse_qs(urlparse(location).query)["redirect_uri"][0]


def test_a_section_host_signs_in_through_the_sites_own_callback(subdomains, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")
    monkeypatch.setattr(config, "DISCORD_CLIENT_SECRET", "test-secret")
    # The deployment's own registered callback and the development fallback are
    # both unset here, so this is the address the server works out itself.
    monkeypatch.delenv("DISCORD_REDIRECT_URI", raising=False)
    monkeypatch.delenv("REPLIT_DEV_DOMAIN", raising=False)
    client = app.test_client()

    # Discord refuses a redirect_uri it has not been given, and `dash.` is not
    # one of them: the sign-in has to name the site's one callback even when it
    # starts on a section host.
    shared = _redirect_uri_param(client.get("/auth/login?next=/staff", base_url="https://dash.nikobot.cc"))
    apex = _redirect_uri_param(client.get("/auth/login?next=/dashboard/staff", base_url="https://nikobot.cc"))

    assert shared == "https://nikobot.cc/auth/callback"
    assert apex == "https://nikobot.cc/auth/callback"


def test_the_callback_stays_with_the_request_host_without_the_switch(monkeypatch):
    monkeypatch.setattr(config, "SUBDOMAIN_ROUTING", False)
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")
    monkeypatch.setattr(config, "DISCORD_CLIENT_SECRET", "test-secret")
    monkeypatch.delenv("DISCORD_REDIRECT_URI", raising=False)
    monkeypatch.delenv("REPLIT_DEV_DOMAIN", raising=False)

    response = app.test_client().get("/auth/login", base_url="https://dash.nikobot.cc")

    # Nothing is routed, so the callback a host asks for is its own — which is
    # what a deployment without sections has always registered.
    assert _redirect_uri_param(response) == "https://dash.nikobot.cc/auth/callback"


def test_a_configured_callback_wins_over_everything(subdomains, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")
    monkeypatch.setenv("DISCORD_REDIRECT_URI", "https://nikobot.cc/auth/callback")
    monkeypatch.setattr(config, "DISCORD_CLIENT_SECRET", "test-secret")

    response = app.test_client().get("/auth/login", base_url="https://dash.nikobot.cc")

    # A deployment that registered its own address keeps it, sections or not.
    assert _redirect_uri_param(response) == "https://nikobot.cc/auth/callback"


@pytest.mark.parametrize("host, path, expected", [
    ("dash.nikobot.cc", "/staff", "/dashboard/staff"),
    ("dash.nikobot.cc", "/", "/dashboard"),
    ("dash.nikobot.cc", "/dashboard/staff", "/dashboard/staff"),
    ("dash.nikobot.cc", "/staff?tab=email", "/dashboard/staff?tab=email"),
    ("dash.nikobot.cc", "/dashboardx", "/dashboard/dashboardx"),
    ("status.nikobot.cc", "/", "/status"),
    ("status.nikobot.cc", "/status", "/status"),
    ("nikobot.cc", "/dashboard/staff", "/dashboard/staff"),
    ("nikobot.cc", "/", "/"),
])
def test_a_short_path_is_remembered_in_its_apex_form(subdomains, host, path, expected):
    assert config.apex_path(host, path) == expected


def test_a_sign_in_on_another_site_continues_where_the_callback_lands(subdomains, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")
    monkeypatch.setenv("DISCORD_REDIRECT_URI", "https://nikobot.cc/auth/callback")
    monkeypatch.setattr(config, "DISCORD_CLIENT_SECRET", "test-secret")

    # A preview host and the site are different sites: the state cookie set on
    # one never reaches the other. The sign-in is handed to the address that
    # receives the callback instead of dying on the state check.
    response = app.test_client().get("/auth/login?next=/dashboard", base_url="https://preview.e2b.app")

    assert response.status_code == 302
    assert response.headers["Location"] == "https://nikobot.cc/auth/login?next=%2Fdashboard"


def test_a_callback_on_another_address_is_not_followed(subdomains, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")
    monkeypatch.setenv("DISCORD_REDIRECT_URI", "https://staging.example.test/auth/callback")
    monkeypatch.setattr(config, "DISCORD_CLIENT_SECRET", "test-secret")

    # A callback that is not the site cannot be followed: sending the visitor
    # there would leave this site for one that may not even exist. The attempt
    # goes ahead and the callback reports both addresses when it fails.
    response = app.test_client().get("/auth/login", base_url="https://nikobot.cc")

    assert _redirect_uri_param(response) == "https://staging.example.test/auth/callback"


def test_a_section_host_signs_in_without_leaving_the_site(subdomains, monkeypatch):
    monkeypatch.setenv("DISCORD_REDIRECT_URI", "https://nikobot.cc/auth/callback")
    monkeypatch.setattr(config, "DISCORD_CLIENT_SECRET", "test-secret")

    # `dash.` and the apex share the site's cookies, so there is nothing to hop
    # over: the button goes straight to Discord.
    response = app.test_client().get("/auth/login?next=/staff", base_url="https://dash.nikobot.cc")

    assert _redirect_uri_param(response) == "https://nikobot.cc/auth/callback"


@pytest.mark.parametrize("client, hostname", [
    ("", "discord.com"),
    ("stable", "discord.com"),
    ("canary", "canary.discord.com"),
    ("PTB", "ptb.discord.com"),
    ("nightly", "discord.com"),
])
def test_a_sign_in_can_choose_the_discord_build(monkeypatch, client, hostname):
    """Canary and PTB keep their own sessions, so a second account can sign in."""
    monkeypatch.setenv("DISCORD_REDIRECT_URI", "https://nikobot.cc/auth/callback")
    monkeypatch.setattr(config, "DISCORD_CLIENT_SECRET", "test-secret")

    query = f"&client={client}" if client else ""
    response = app.test_client().get(f"/auth/login?next=/dashboard{query}", base_url="https://nikobot.cc")
    location = response.headers["Location"]

    # Only the host changes: the client id, callback and state are the same
    # request either way, so Discord still checks the registered callback.
    assert location.startswith(f"https://{hostname}/oauth2/authorize?")
    params = parse_qs(urlparse(location).query)
    assert params["redirect_uri"][0] == "https://nikobot.cc/auth/callback"
    assert params["response_type"] == ["code"]
    assert params["state"]


def test_a_resent_sign_in_keeps_the_chosen_build(subdomains, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")
    monkeypatch.setenv("DISCORD_REDIRECT_URI", "https://nikobot.cc/auth/callback")
    monkeypatch.setattr(config, "DISCORD_CLIENT_SECRET", "test-secret")

    # A preview host hands the sign-in to the site that receives the callback;
    # the build has to travel with it or the second leg would land on stable.
    response = app.test_client().get("/auth/login?next=/dashboard&client=canary", base_url="https://preview.e2b.app")

    assert response.headers["Location"] == "https://nikobot.cc/auth/login?next=%2Fdashboard&client=canary"


def _state_param(response) -> str:
    return parse_qs(urlparse(response.headers["Location"]).query).get("state", [""])[0]


def _start_sign_in(monkeypatch, path: str = "/dashboard/staff", host: str = "dash.nikobot.cc") -> str:
    """Run ``/auth/login`` the way a section host does and return its state."""
    from types import SimpleNamespace
    from webapp.routes import auth_routes

    monkeypatch.setenv("DISCORD_REDIRECT_URI", "https://nikobot.cc/auth/callback")
    monkeypatch.setattr(config, "DISCORD_CLIENT_SECRET", "test-secret")
    # The callback would otherwise call Discord; an unusable code is enough to
    # prove the state was accepted, because the session check comes first.
    monkeypatch.setattr(auth_routes, "discord_request", lambda *a, **k: SimpleNamespace(ok=False))

    response = app.test_client().get(f"/auth/login?next={path}", base_url=f"https://{host}")
    return _state_param(response)


def test_a_callback_without_a_state_says_so(subdomains):
    response = app.test_client().get("/auth/callback?code=x", base_url="https://nikobot.cc")

    location = response.headers["Location"]
    # A callback opened directly is a different failure from a stale link, and
    # saying which one it was is what makes it diagnosable.
    assert "error=no_state" in location
    assert "to=nikobot.cc" in location


def test_a_tampered_state_is_reported_as_a_stale_link(subdomains):
    response = app.test_client().get("/auth/callback?state=abc.def&code=x", base_url="https://nikobot.cc")

    location = response.headers["Location"]
    assert "error=invalid_state" in location
    assert "to=nikobot.cc" in location


def test_an_expired_state_is_rejected(subdomains, monkeypatch):
    from webapp.routes import auth_routes

    state = _start_sign_in(monkeypatch)
    monkeypatch.setattr(auth_routes, "_OAUTH_STATE_MAX_AGE", -1)

    response = app.test_client().get(f"/auth/callback?state={state}&code=x", base_url="https://nikobot.cc")

    assert "error=invalid_state" in response.headers["Location"]


def test_the_state_alone_verifies_the_sign_in(subdomains, monkeypatch):
    state = _start_sign_in(monkeypatch)

    # A client that has never seen this site: no cookies at all. The signature in
    # the state is the whole check, so the sign-in still gets past it.
    response = app.test_client().get(f"/auth/callback?state={state}&code=x", base_url="https://nikobot.cc")

    location = response.headers["Location"]
    assert "error=no_state" not in location
    assert "error=invalid_state" not in location
    assert "error=token_exchange_failed" in location


def test_a_stale_duplicate_session_cookie_does_not_block_the_sign_in(subdomains, monkeypatch):
    state = _start_sign_in(monkeypatch)

    # Production sent two ``session`` cookies — an old host-only copy and the new
    # domain one — and the server read the first, so every callback looked like
    # an expired link. Nothing reads that cookie any more; this is the guard.
    response = app.test_client().get(
        f"/auth/callback?state={state}&code=x",
        base_url="https://nikobot.cc",
        headers={"Cookie": "session=stale-host-only; session=stale-domain"},
    )

    assert "error=token_exchange_failed" in response.headers["Location"]
    # ...and the dead cookie is cleaned up on the way out.
    cleared = [header for header in response.headers.getlist("Set-Cookie") if header.startswith("session=")]
    assert cleared


def test_a_sign_in_that_completes_lands_on_the_section_host(subdomains, monkeypatch):
    from types import SimpleNamespace
    from webapp.routes import auth_routes

    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")
    monkeypatch.setenv("DISCORD_REDIRECT_URI", "https://nikobot.cc/auth/callback")
    monkeypatch.setattr(config, "DISCORD_CLIENT_SECRET", "test-secret")
    # A completed sign-in needs a key to sign its session cookie; a blank secret
    # is its own configuration screen, covered by its own tests.
    monkeypatch.setattr(config, "SESSION_SECRET", "test-secret")
    monkeypatch.setattr(
        auth_routes,
        "discord_request",
        lambda *a, **k: SimpleNamespace(
            ok=True,
            json=lambda: {"access_token": "token", "refresh_token": "refresh", "expires_in": 3600, "scope": "identify"},
        ),
    )
    monkeypatch.setattr(auth_routes, "discord_get", lambda path, token: {"id": "42", "username": "tester"})

    client = app.test_client()
    state = _state_param(client.get("/auth/login?next=/dashboard/staff", base_url="https://dash.nikobot.cc"))
    done = client.get(f"/auth/callback?state={state}&code=abc", base_url="https://nikobot.cc")

    # The whole round trip, exactly as production runs it: sign in on ``dash.``,
    # come back to the callback, and land signed in on the section host.
    assert done.headers["Location"] == "https://dash.nikobot.cc/staff"


def test_a_finished_sign_in_returns_to_the_section_host(subdomains, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")
    from webapp.routes import auth_routes

    state = auth_routes._encode_oauth_state("/dashboard/staff", "/dashboard", "dash.nikobot.cc")
    sign_in = auth_routes._decode_oauth_state(state)

    assert auth_routes._oauth_destination(sign_in["r"], sign_in["n"]) == "https://dash.nikobot.cc/staff"


def test_an_apex_sign_in_stays_on_the_apex(subdomains, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")
    from webapp.routes import auth_routes

    state = auth_routes._encode_oauth_state("/dashboard/staff", "", "nikobot.cc")
    sign_in = auth_routes._decode_oauth_state(state)

    assert auth_routes._oauth_destination(sign_in["r"], sign_in["n"]) == "/dashboard/staff"


def test_the_helpers_are_inert_without_the_switch(monkeypatch):
    monkeypatch.setattr(config, "SUBDOMAIN_ROUTING", False)
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")

    response = app.test_client().get("/dashboard/staff", base_url="https://dash.nikobot.cc")

    # With the feature off a ``dash.`` host is just another host for the site.
    assert response.status_code == 200
    assert '"prefix"' not in response.get_data(as_text=True)
