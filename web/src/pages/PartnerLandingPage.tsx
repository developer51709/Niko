import { useEffect, useState } from "react";
import { getPublicPartner } from "../api";
import { Footer } from "../components/Footer";
import { Icon } from "../components/Icon";
import { PublicHeader } from "../components/PublicHeader";
import { useBotConfig } from "../hooks/useBotConfig";
import { useStrings } from "../i18n";
import { siteHref } from "../router";
import type { PartnerPublic } from "../types";

/**
 * Public landing page for an issued partner link:
 * https://partner.nikobot.cc/<slug> (or /partner/<slug> on the apex).
 * It advertises Niko and names the server as an official partner.
 */
export function PartnerLandingPage({ slug }: { slug: string }) {
  const config = useBotConfig();
  const { t } = useStrings("partner-landing");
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
        if (!active) return;
        // The API says "Partner not found." for a missing or inactive link;
        // the catalogue carries the translated wording for that case.
        const message = reason instanceof Error ? reason.message : "";
        setError(message && message !== "Partner not found." ? message : "");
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
            <p>{t("loading")}</p>
          </div>
        ) : error || !partner ? (
          <div className="partner-landing-state">
            <span className="eyebrow">{t("error.eyebrow")}</span>
            <h1>{t("error.title")}</h1>
            <p>{error || t("error.body")}</p>
            <a className="button button-primary" href={siteHref("/")}>{t("error.back")}</a>
          </div>
        ) : (
          <>
            <section className="partner-hero partner-landing-hero">
              <div className="partner-hero-copy">
                <div className="eyebrow">{t("hero.eyebrow")}</div>
                <h1>
                  {partner.guild_name}
                  <br />
                  <em>{t("hero.titleEm")}</em>
                </h1>
                <p>{t("hero.body", { name: partner.guild_name })}</p>
                <div className="partner-actions">
                  <a className="button button-primary" href={inviteUrl} target="_blank" rel="noreferrer">
                    {t("hero.add")} <Icon name="external" />
                  </a>
                  <a className="button button-muted" href={siteHref("/discord")}>
                    {t("hero.support")} <Icon name="arrow" />
                  </a>
                </div>
              </div>

              <div className="partner-card partner-card-official" aria-label={t("card.aria")}>
                <div className="partner-card-inner">
                  <div className="partner-card-head">
                    {partner.guild_icon_url ? (
                      <img className="partner-guild-icon" src={partner.guild_icon_url} alt="" />
                    ) : (
                      <span className="partner-card-mark">{partner.guild_name.slice(0, 1)}</span>
                    )}
                    <div>
                      <strong>{partner.guild_name}</strong>
                      <small>{t("card.subtitle")}</small>
                    </div>
                  </div>
                  <p className="partner-card-lead">{t("card.lead")}</p>
                  <div className="partner-card-section">
                    <p className="partner-card-heading">{t("card.heading")}</p>
                    <ul>
                      <li><b>{t("card.moderation")}</b> {t("card.moderation.body")}</li>
                      <li><b>{t("card.community")}</b> {t("card.community.body")}</li>
                      <li><b>{t("card.support")}</b> {t("card.support.body")}</li>
                    </ul>
                  </div>
                </div>
                <span className="partner-card-caption">{t("card.caption")}</span>
              </div>
            </section>

            <section className="partner-section">
              <div className="partner-section-heading">
                <div className="section-kicker">{t("section.kicker")}</div>
                <h2>{t("section.title")}</h2>
                <p>{t("section.body")}</p>
              </div>
              <div className="partner-grid">
                <article className="partner-tile">
                  <span className="partner-tile-icon"><Icon name="shield" /></span>
                  <h3>{t("tile.moderation.title")}</h3>
                  <p>{t("tile.moderation.body")}</p>
                </article>
                <article className="partner-tile">
                  <span className="partner-tile-icon"><Icon name="chart" /></span>
                  <h3>{t("tile.fun.title")}</h3>
                  <p>{t("tile.fun.body")}</p>
                </article>
                <article className="partner-tile">
                  <span className="partner-tile-icon"><Icon name="message" /></span>
                  <h3>{t("tile.support.title")}</h3>
                  <p>{t("tile.support.body")}</p>
                </article>
              </div>
            </section>

            <section className="partner-cta">
              <div>
                <div className="section-kicker">{t("cta.kicker", { name: partner.guild_name })}</div>
                <h2>{t("cta.title")}</h2>
                <p>{t("cta.body")}</p>
              </div>
              <div className="partner-cta-actions">
                <a className="button button-primary" href={inviteUrl} target="_blank" rel="noreferrer">
                  {t("hero.add")} <Icon name="external" />
                </a>
                <a className="button button-muted" href={siteHref("/discord")}>
                  {t("hero.support")} <Icon name="arrow" />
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
