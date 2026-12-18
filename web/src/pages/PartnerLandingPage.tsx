import { useEffect, useState } from "react";
import { getPublicPartner } from "../api";
import { Footer } from "../components/Footer";
import { Icon } from "../components/Icon";
import { PublicHeader } from "../components/PublicHeader";
import { useBotConfig } from "../hooks/useBotConfig";
import { siteHref } from "../router";
import type { PartnerPublic } from "../types";

/**
 * Public landing page for an issued partner link:
 * https://partner.nikobot.cc/<slug> (or /partner/<slug> on the apex).
 * It advertises Niko and names the server as an official partner.
 */
export function PartnerLandingPage({ slug }: { slug: string }) {
  const config = useBotConfig();
  const [partner, setPartner] = useState<PartnerPublic | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    setPartner(null);
    getPublicPartner(slug)
      .then((result) => {
        if (active) setPartner(result.partner);
      })
      .catch((reason) => {
        if (active) setError(reason instanceof Error ? reason.message : "Partner not found.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => { active = false; };
  }, [slug]);

  const inviteUrl = config?.invite_url || "#";

  return (
    <>
      <PublicHeader page="support" />
      <main className="shell page-main partner-page partner-landing-page">
        {loading ? (
          <div className="partner-landing-state">
            <span className="loading-ring" />
            <p>Loading partner page…</p>
          </div>
        ) : error || !partner ? (
          <div className="partner-landing-state">
            <span className="eyebrow">Partner not found</span>
            <h1>That partner link is not active.</h1>
            <p>{error || "This partner page does not exist or is no longer active."}</p>
            <a className="button button-primary" href={siteHref("/")}>Back to Niko</a>
          </div>
        ) : (
          <>
            <section className="partner-hero partner-landing-hero">
              <div className="partner-hero-copy">
                <div className="eyebrow">Official Niko partner</div>
                <h1>
                  {partner.guild_name}
                  <br />
                  <em>is an official Niko partner.</em>
                </h1>
                <p>
                  {partner.guild_name} chose Niko to look after moderation, tickets, leveling,
                  music, games and more for its community. Add Niko to your own Discord server
                  to see what it can do for your community.
                </p>
                <div className="partner-actions">
                  <a className="button button-primary" href={inviteUrl} target="_blank" rel="noreferrer">
                    Add Niko to your server <Icon name="external" />
                  </a>
                  <a className="button button-muted" href={siteHref("/discord")}>
                    Join the support server <Icon name="arrow" />
                  </a>
                </div>
                <p className="partner-note">
                  Partner link: <strong>{partner.partner_url}</strong>
                </p>
              </div>

              <div className="partner-card partner-card-official" aria-label="Official partner">
                <div className="partner-card-inner">
                  <div className="partner-card-head">
                    {partner.guild_icon_url ? (
                      <img className="partner-guild-icon" src={partner.guild_icon_url} alt="" />
                    ) : (
                      <span className="partner-card-mark">{partner.guild_name.slice(0, 1)}</span>
                    )}
                    <div>
                      <strong>{partner.guild_name}</strong>
                      <small>Official Niko partner</small>
                    </div>
                  </div>
                  <p className="partner-card-lead">
                    A Niko community. Moderation that stays calm, tickets that stay organized,
                    and features your members will actually use.
                  </p>
                  <div className="partner-card-section">
                    <p className="partner-card-heading">Why join Niko</p>
                    <ul>
                      <li><b>Moderation</b> — warnings, timeouts and AutoMod in plain language</li>
                      <li><b>Engagement</b> — leveling, economy, games and music</li>
                      <li><b>Support</b> — tickets, help forum and a full dashboard</li>
                    </ul>
                  </div>
                  <div className="partner-card-buttons">
                    <span>Add Niko</span>
                    <span>Official partner</span>
                    <span>Support</span>
                  </div>
                </div>
                <span className="partner-card-caption">Recognized as an official Niko partner</span>
              </div>
            </section>

            <section className="partner-section">
              <div className="partner-section-heading">
                <div className="section-kicker">What Niko does</div>
                <h2>Built for communities like yours.</h2>
                <p>
                  Niko is a Discord companion that handles the busywork so your staff can focus on
                  your members. Set it up from a clear dashboard instead of a wall of commands.
                </p>
              </div>
              <div className="partner-grid">
                <article className="partner-tile">
                  <span className="partner-tile-icon"><Icon name="shield" /></span>
                  <h3>Moderation that explains itself</h3>
                  <p>Warnings, timeouts and AutoMod tell members what happened, so rule breaks do not turn into arguments.</p>
                </article>
                <article className="partner-tile">
                  <span className="partner-tile-icon"><Icon name="chart" /></span>
                  <h3>Reasons to stay</h3>
                  <p>Leveling, an economy, games, music and giveaways give your community a reason to come back tomorrow.</p>
                </article>
                <article className="partner-tile">
                  <span className="partner-tile-icon"><Icon name="message" /></span>
                  <h3>Help without a queue</h3>
                  <p>Private tickets, a public help forum and an assistant that answers small questions for your team.</p>
                </article>
              </div>
            </section>

            <section className="partner-cta">
              <div>
                <div className="section-kicker">Supported by {partner.guild_name}</div>
                <h2>Ready to try Niko?</h2>
                <p>Add Niko to your server in one click. Questions are welcome in the support server.</p>
              </div>
              <div className="partner-cta-actions">
                <a className="button button-primary" href={inviteUrl} target="_blank" rel="noreferrer">
                  Add Niko to your server <Icon name="external" />
                </a>
                <a className="button button-muted" href={siteHref("/discord")}>
                  Join the support server <Icon name="arrow" />
                </a>
              </div>
            </section>
          </>
        )}
      </main>
      <Footer />
    </>
  );
}
