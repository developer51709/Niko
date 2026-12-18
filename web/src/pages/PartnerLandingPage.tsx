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
                  {partner.guild_name} uses Niko for moderation, tickets, leveling, music and
                  more. If you run a Discord server and want the same tools, you can add Niko
                  with the button below.
                </p>
                <div className="partner-actions">
                  <a className="button button-primary" href={inviteUrl} target="_blank" rel="noreferrer">
                    Add Niko to your server <Icon name="external" />
                  </a>
                  <a className="button button-muted" href={siteHref("/discord")}>
                    Join the support server <Icon name="arrow" />
                  </a>
                </div>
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
                    A quick look at what Niko handles on a Discord server.
                  </p>
                  <div className="partner-card-section">
                    <p className="partner-card-heading">What Niko covers</p>
                    <ul>
                      <li><b>Moderation:</b> warnings, timeouts and AutoMod with clear reasons</li>
                      <li><b>Community:</b> levels, coins, games and music</li>
                      <li><b>Support:</b> private tickets, a help forum and a web dashboard</li>
                    </ul>
                  </div>
                </div>
                <span className="partner-card-caption">One of our partner servers</span>
              </div>
            </section>

            <section className="partner-section">
              <div className="partner-section-heading">
                <div className="section-kicker">About Niko</div>
                <h2>A Discord bot for moderation, tickets and more.</h2>
                <p>
                  Niko handles moderation, tickets, levels, music and other server tools from one
                  bot. You set it up from the web dashboard, so your staff does not need to learn
                  a long list of commands.
                </p>
              </div>
              <div className="partner-grid">
                <article className="partner-tile">
                  <span className="partner-tile-icon"><Icon name="shield" /></span>
                  <h3>Moderation with clear reasons</h3>
                  <p>Warnings, timeouts and AutoMod show the reason for each action, so members know what went wrong.</p>
                </article>
                <article className="partner-tile">
                  <span className="partner-tile-icon"><Icon name="chart" /></span>
                  <h3>More to do between chats</h3>
                  <p>Members can earn levels and coins, play games, listen to music and enter the weekly lottery.</p>
                </article>
                <article className="partner-tile">
                  <span className="partner-tile-icon"><Icon name="message" /></span>
                  <h3>Tickets and a help forum</h3>
                  <p>Private tickets keep sensitive issues out of public chat, and the help forum lets members ask questions that others can answer.</p>
                </article>
              </div>
            </section>

            <section className="partner-cta">
              <div>
                <div className="section-kicker">Supported by {partner.guild_name}</div>
                <h2>Want Niko on your server?</h2>
                <p>Add it with the button below. If you have questions, ask in the support server.</p>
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
