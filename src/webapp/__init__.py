"""Flask web application package entrypoint."""

from .server import app, configure_bot, public_base_url, redirect_uri

# Import routes after the shared application setup so decorators register them
# on the same Flask instance exposed to the API server.
from .routes import (  # noqa: E402,F401
    auth_routes,
    team_routes,
    staff_management_routes,
    maintenance_routes,
    staff_email_routes,
    staff_analytics_routes,
    staff_broadcast_routes,
    log_routes,
    owner_routes,
    honeypot_routes,
    public_routes,
    developer_routes,
    developer_application_routes,
    dashboard_routes,
    notifier_routes,
    booster_routes,
    donation_routes,
    premium_routes,
    partner_routes,
    privacy_routes,
    discord_text_routes,
    transcript_routes,
    application_routes,
    team_recruitment_routes,
    economy_routes,
    guild_economy_routes,
    server_backup_routes,
    referral_routes,
    site_routes,
    music_activity_routes,
    lastfm_routes,
    security_decoy_routes,
    appeal_routes,
    proxy_worker_routes,
    lavalink_routes,
    interaction_routes,
    verification_routes,
    internal_routes,
    mcp_routes,
)

__all__ = ["app", "configure_bot", "public_base_url", "redirect_uri"]
