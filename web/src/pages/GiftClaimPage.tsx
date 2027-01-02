import { useCallback, useEffect, useMemo, useState } from "react";
import { api, ApiError, getAuth } from "../api";
import { Icon } from "../components/Icon";
import { PublicHeader } from "../components/PublicHeader";
import { useStrings } from "../i18n";
import { currentPath, dashboardHref, giftHref, siteHref } from "../router";

/**
 * Gift claim page on the gift subdomain.
 *
 * The link carries an opaque gift id. The recipient signs in, picks one of
 * their servers (membership is the rule, not Manage Server), and the server
 * receives the gifted term. The API enforces the same membership check.
 */

type Gift = {
  months: number;
  status: string;
  available: boolean;
  label?: string | null;
  gifter_name?: string | null;
  guild_id?: string | null;
  guild_name?: string | null;
};

type GiftTarget = {
  id: string;
  name: string;
  icon_url: string | null;
  member_count: number;
  premium: { active: boolean; expires_at?: string | null } | null;
};

type ClaimResult = {
  ok: boolean;
  gift: Gift;
  premium: { active?: boolean; expires_at?: string | null } | null;
  guild_id: string;
};

function giftToken() {
  const parts = currentPath().split("/").filter(Boolean);
  if (parts[0] !== "gift" || parts[1] !== "claim" || !parts[2]) return "";
  try {
    return decodeURIComponent(parts[2]);
  } catch {
    return "";
  }
}

function formatDate(value?: string | null) {
  if (!value) return null;
  const parsed = new Date(value.includes("T") ? value : value.replace(" ", "T") + "Z");
  if (Number.isNaN(parsed.getTime())) return null;
  return parsed.toLocaleDateString(undefined, { day: "numeric", month: "long", year: "numeric" });
}

function monthLabel(months: number, t: (key: string, values?: Record<string, string | number>) => string) {
  return t(months === 1 ? "months.one" : "months.many", { count: months });
}

export function GiftClaimPage() {
  const { t } = useStrings("gift");
  const token = useMemo(() => giftToken(), []);

  const [gift, setGift] = useState<Gift | null>(null);
  const [giftError, setGiftError] = useState("");
  const [giftLoading, setGiftLoading] = useState(Boolean(token));
  const [authenticated, setAuthenticated] = useState(false);
  const [authChecked, setAuthChecked] = useState(false);
  const [csrf, setCsrf] = useState("");
  const [targets, setTargets] = useState<GiftTarget[] | null>(null);
  const [targetsError, setTargetsError] = useState("");
  const [guildId, setGuildId] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<ClaimResult | null>(null);

  const loginHref = useMemo(
    () => `/auth/login?next=${encodeURIComponent(window.location.pathname + window.location.search)}`,
    [],
  );

  const loadGift = useCallback(async () => {
    if (!token) {
      setGiftLoading(false);
      setGiftError(t("claim.missing"));
      return;
    }
    setGiftError("");
    try {
      const response = await api<{ gift: Gift }>(`/api/premium/gifts/${encodeURIComponent(token)}`);
      setGift(response.gift);
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 404) {
        setGiftError(t("claim.missing"));
      } else {
        setGiftError(reason instanceof Error ? reason.message : t("claim.unavailable"));
      }
    } finally {
      setGiftLoading(false);
    }
  }, [t, token]);

  const loadAuth = useCallback(async () => {
    try {
      const auth = await getAuth();
      setAuthenticated(Boolean(auth.authenticated));
      setCsrf(auth.csrf_token || "");
    } catch {
      setAuthenticated(false);
    } finally {
      setAuthChecked(true);
    }
  }, []);

  const loadTargets = useCallback(async () => {
    if (!authenticated) return;
    setTargetsError("");
    setTargets(null);
    try {
      const response = await api<{ guilds: GiftTarget[] }>("/api/premium/gift-targets");
      setTargets(response.guilds);
      if (!guildId && response.guilds.length === 1) setGuildId(response.guilds[0].id);
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 401) {
        setAuthenticated(false);
        setTargets([]);
      } else {
        setTargets([]);
        setTargetsError(reason instanceof Error ? reason.message : t("error.servers"));
      }
    }
  }, [authenticated, guildId, t]);

  useEffect(() => {
    // Read the CSRF token before the public gift request starts, so the two
    // responses cannot race on the session cookie.
    void loadAuth().then(() => loadGift());
  }, [loadGift, loadAuth]);

  useEffect(() => {
    if (authenticated && gift?.available && !result) {
      void loadTargets();
    }
  }, [authenticated, gift?.available, loadTargets, result]);

  const claim = async () => {
    if (busy || !guildId) return;
    setBusy(true);
    setError("");
    try {
      const response = await api<ClaimResult>(`/api/premium/gifts/${encodeURIComponent(token)}/claim`, {
        method: "POST",
        headers: csrf ? { "X-CSRF-Token": csrf } : undefined,
        body: JSON.stringify({ guild_id: guildId }),
      });
      setResult(response);
      setGift(response.gift);
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 401) {
        setAuthenticated(false);
        setError(t("error.signIn"));
      } else {
        setError(reason instanceof Error ? reason.message : t("claim.failed"));
        if (reason instanceof ApiError && reason.status === 409) {
          void loadGift();
        }
      }
    } finally {
      setBusy(false);
    }
  };

  const selectedTarget = targets?.find((target) => target.id === guildId) || null;
  const claimedGuildName =
    result?.gift.guild_name ||
    selectedTarget?.name ||
    gift?.guild_name ||
    t("step.serverFallback", { id: result?.guild_id || gift?.guild_id || "" });
  const doneDate = formatDate(result?.premium?.expires_at || null);

  return (
    <>
      <PublicHeader page="gift" />
      <main className="billing-page">
        <div className="billing-glow" aria-hidden="true" />
        <section className="billing-card" aria-labelledby="gift-claim-title">
          <header className="billing-head">
            <span className="billing-eyebrow">
              <span className="billing-dot" aria-hidden="true" />
              {t("claim.eyebrow")}
            </span>
            <h1 id="gift-claim-title">{result ? t("claim.doneTitle") : t("claim.title")}</h1>
            {gift?.available && (
              <p>{t("claim.body", { term: monthLabel(gift.months, t) })}</p>
            )}
            {gift?.label && <p className="billing-hint">{gift.label}</p>}
            {gift?.gifter_name && (
              <p className="billing-hint">{t("claim.from", { name: gift.gifter_name })}</p>
            )}
          </header>

          {giftLoading && (
            <div className="billing-loading"><span className="loading-ring" /><p>{t("claim.loading")}</p></div>
          )}

          {!giftLoading && giftError && (
            <div className="billing-body">
              <p className="billing-error" role="alert">{giftError}</p>
              <div className="billing-done-actions">
                <button type="button" className="billing-primary" onClick={() => window.location.assign(siteHref("/"))}>
                  {t("claim.backSite")}
                </button>
              </div>
            </div>
          )}

          {!giftLoading && !giftError && gift && result && (
            <div className="billing-body billing-done">
              <span className="billing-done-mark" aria-hidden="true"><Icon name="check" /></span>
              <p>
                {doneDate
                  ? t("claim.doneUntil", {
                      server: claimedGuildName,
                      term: monthLabel(gift.months, t),
                      date: doneDate,
                    })
                  : t("claim.doneBody", {
                      server: claimedGuildName,
                      term: monthLabel(gift.months, t),
                    })}
              </p>
              <div className="billing-done-actions">
                <button type="button" className="billing-primary" onClick={() => window.location.assign(dashboardHref())}>
                  {t("claim.openDashboard")}
                  <Icon name="arrow" />
                </button>
                <button type="button" className="billing-ghost" onClick={() => window.location.assign(giftHref("/"))}>
                  {t("claim.giftAnother")}
                </button>
                <button type="button" className="billing-ghost" onClick={() => window.location.assign(siteHref("/"))}>
                  {t("claim.backSite")}
                </button>
              </div>
            </div>
          )}

          {!giftLoading && !giftError && gift && !result && !gift.available && (
            <div className="billing-body">
              <p className="billing-hint">
                {gift.status === "claimed"
                  ? gift.guild_name
                    ? t("claim.claimedFor", { server: gift.guild_name })
                    : t("claim.claimed")
                  : t("claim.revoked")}
              </p>
              <div className="billing-done-actions">
                <button type="button" className="billing-primary" onClick={() => window.location.assign(giftHref("/"))}>
                  {t("claim.giftAnother")}
                </button>
                <button type="button" className="billing-ghost" onClick={() => window.location.assign(siteHref("/"))}>
                  {t("claim.backSite")}
                </button>
              </div>
            </div>
          )}

          {!giftLoading && !giftError && gift && gift.available && !result && (
            <div className="billing-body">
              {!authChecked && (
                <div className="billing-loading"><span className="loading-ring" /><p>{t("claim.authChecking")}</p></div>
              )}

              {authChecked && !authenticated && (
                <div className="billing-field">
                  <p className="billing-label">{t("claim.signInTitle")}</p>
                  <p className="billing-hint">{t("claim.signInAfter")}</p>
                  <button type="button" className="billing-primary" onClick={() => window.location.assign(loginHref)}>
                    {t("claim.signIn")}
                    <Icon name="arrow" />
                  </button>
                </div>
              )}

              {authChecked && authenticated && (
                <>
                  <div className="billing-field">
                    <span className="billing-label">{t("claim.chooseTitle")}</span>
                    <p className="billing-hint">{t("claim.chooseHint")}</p>
                    {targets === null ? (
                      <div className="billing-skeleton" aria-hidden="true" />
                    ) : targets.length === 0 ? (
                      <p className="billing-hint">{t("claim.noServers")}</p>
                    ) : (
                      <div className="billing-targets" role="radiogroup" aria-label={t("claim.chooseTitle")}>
                        {targets.map((target) => (
                          <button
                            key={target.id}
                            type="button"
                            role="radio"
                            aria-checked={guildId === target.id}
                            className={`billing-target${guildId === target.id ? " is-selected" : ""}`}
                            onClick={() => setGuildId(target.id)}
                          >
                            <span className="billing-target-icon">
                              {target.icon_url ? <img src={target.icon_url} alt="" /> : <b>{target.name.slice(0, 1)}</b>}
                            </span>
                            <span className="billing-target-text">
                              <strong>{target.name}</strong>
                              <small>
                                {target.premium?.active
                                  ? t("server.premiumUntil", { date: formatDate(target.premium.expires_at) || t("server.later") })
                                  : t("server.members", { count: target.member_count.toLocaleString() })}
                              </small>
                            </span>
                            {target.premium?.active && <span className="billing-chip">{t("server.chip")}</span>}
                          </button>
                        ))}
                      </div>
                    )}
                    {targetsError && <p className="billing-error" role="alert">{targetsError}</p>}
                  </div>
                  {error && <p className="billing-error" role="alert">{error}</p>}
                  <button
                    type="button"
                    className="billing-primary"
                    disabled={busy || !guildId}
                    onClick={() => void claim()}
                  >
                    {busy ? t("claim.applying") : t("claim.action")}
                    <Icon name="arrow" />
                  </button>
                </>
              )}
              {!authenticated && error && <p className="billing-error" role="alert">{error}</p>}
            </div>
          )}

        </section>
      </main>
    </>
  );
}
