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
  // The addresses this host answers, ready to click. A row that needs a key
  // says so: the list must not promise a free answer it does not give.
  const paths = [
    { path: "/v1/openapi.json", key: false },
    { path: "/v1/economy/leaderboard", key: true },
    { path: "/health", key: false },
  ];

  return (
    <main className="shell page-main api-host-page">
      <section className="api-host-card">
        <div className="api-host-brand"><Brand /></div>
        <span className="api-host-code">{t("api.eyebrow")}</span>
        <h1>{t("api.title")}</h1>
        <p className="api-host-body">{t("api.body")}</p>
        <ul className="api-host-paths">
          {paths.map((endpoint) => (
            <li key={endpoint.path}>
              <span className="api-host-method">GET</span>
              <a href={endpoint.path}><code>{endpoint.path}</code></a>
              {endpoint.key && <span className="api-host-note">{t("api.keyRequired")}</span>}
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
