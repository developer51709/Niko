import { Brand } from "../components/Brand";
import { Icon } from "../components/Icon";
import { useStrings } from "../i18n";
import { siteOrigin } from "../router";

/**
 * What the API host serves.
 *
 * `api.example.com` answers the developer API and no website page, so a
 * visitor who opens it in a browser gets this index — the paths it answers, the
 * document that describes them and the way back to the site — instead of the
 * 404 page. Nothing is missing on this host; it just is not a website. It
 * carries no site header or footer, because none of that navigation resolves
 * here, and every link out is absolute against the site's own origin.
 */
export function ApiHostPage() {
  const { t } = useStrings("not-found");
  const site = siteOrigin();
  // Without a configured origin the server could not name the site; the links
  // then stay relative rather than inventing an address.
  const home = site ? `${site}/` : "/";
  const docs = site ? `${site}/developers` : "/developers";
  const siteLabel = site.replace(/^https?:\/\//, "") || window.location.host;
  const paths = ["/v1/openapi.json", "/v1/economy/leaderboard", "/health"];

  return (
    <main className="shell page-main api-host-page">
      <section className="api-host-card">
        <div className="api-host-brand"><Brand /></div>
        <span className="api-host-code">{t("api.eyebrow")}</span>
        <h1>{t("api.title")}</h1>
        <p className="api-host-body">{t("api.body")}</p>
        {/* The addresses this host does answer, ready to click: each one is a
            JSON response, so the page is also a way to try the API. */}
        <ul className="api-host-paths">
          {paths.map((path) => (
            <li key={path}>
              <span className="api-host-method">GET</span>
              <a href={path}><code>{path}</code></a>
            </li>
          ))}
        </ul>
        <div className="api-host-actions">
          <a className="button button-primary" href={docs}>{t("action.api")} <Icon name="arrow" /></a>
          <a className="button button-muted" href={home}>{t("action.site")}</a>
        </div>
        <p className="api-host-target">
          <code>{window.location.host}</code>
          <Icon name="arrow" />
          <code>{siteLabel}</code>
        </p>
      </section>
    </main>
  );
}
