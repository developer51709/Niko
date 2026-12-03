import { useCallback, useEffect, useState } from "react";
import {
  banOwnerHoneypotIp,
  deleteOwnerHoneypotRecords,
  getOwnerHoneypot,
  saveOwnerHoneypotSettings,
  unbanOwnerHoneypotIp,
} from "../../api";
import { AnimatedDetails } from "../AnimatedDetails";
import { Icon } from "../Icon";
import { LoadingCard } from "../LoadingCard";
import { Switch } from "../dashboard/Switch";
import { useStrings } from "../../i18n";
import { formatNumber } from "../../utils/format";
import { registerContextMenuExtras } from "../../utils/contextMenu";
import { notifyError, notifyLoading, notifySuccess } from "../../utils/toast";
import type { HoneypotHit, HoneypotResponse, HoneypotSettings } from "../../types";
import { HoneypotRecordDialog } from "./HoneypotRecordDialog";

const TOAST_KEY = "owner-honeypot";

type Draft = {
  enabled: boolean;
  threshold: string;
  window_seconds: string;
  cooldown_seconds: string;
  records_enabled: boolean;
};

function toDraft(settings: HoneypotSettings): Draft {
  return {
    enabled: settings.enabled,
    threshold: String(settings.threshold),
    window_seconds: String(settings.window_seconds),
    cooldown_seconds: String(settings.cooldown_seconds),
    records_enabled: settings.records_enabled ?? true,
  };
}

function fileSize(bytes: number) {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${Math.max(0, Math.round(bytes))} B`;
}

/** What the clipboard gets: the row as it reads, plus what it does not show. */
function hitDetails(hit: HoneypotHit) {
  return [
    `IP: ${hit.ip}`,
    `Hits: ${hit.hits}`,
    `First seen: ${when(hit.first_seen)}`,
    `Last seen: ${when(hit.last_seen)}`,
    `Last request: ${hit.last_method} ${hit.last_path}`,
    `Host: ${hit.last_host || "unknown"}`,
    `User agent: ${hit.last_user_agent || "unknown"}`,
    `Banned: ${hit.banned ? "yes" : "no"}`,
  ].join("\n");
}

function when(timestamp: number | null | undefined) {
  if (!timestamp) return "—";
  const date = new Date(timestamp * 1000);
  return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString();
}

function duration(seconds: number) {
  if (seconds >= 86400) return `${Math.round(seconds / 86400)}d`;
  if (seconds >= 3600) return `${Math.round(seconds / 3600)}h`;
  if (seconds >= 60) return `${Math.round(seconds / 60)}m`;
  return `${Math.max(1, Math.round(seconds))}s`;
}

export function HoneypotView({ csrfToken }: { csrfToken?: string }) {
  const { t } = useStrings("staff");
  const [data, setData] = useState<HoneypotResponse | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const [recordsIp, setRecordsIp] = useState<string | null>(null);

  const apply = useCallback((payload: HoneypotResponse) => {
    setData(payload);
    setDraft(toDraft(payload.settings));
    setError(payload.error || "");
  }, []);

  const load = useCallback(async (announce = false) => {
    if (announce) notifyLoading(t("honeypot.refreshing"), TOAST_KEY);
    try {
      const payload = await getOwnerHoneypot();
      apply(payload);
      if (announce) notifySuccess(t("honeypot.refreshed"), TOAST_KEY);
    } catch (cause) {
      const message = cause instanceof Error ? cause.message : t("honeypot.loadFailed");
      setError(message);
      if (announce) notifyError(message, TOAST_KEY);
    } finally {
      setLoading(false);
    }
  }, [apply, t]);

  useEffect(() => {
    void load();
  }, [load]);

  const ban = async (ip: string) => {
    if (busy) return;
    if (!window.confirm(t("honeypot.banConfirm", { ip }))) return;
    setBusy(`ban:${ip}`);
    notifyLoading(t("honeypot.banning", { ip }), TOAST_KEY);
    try {
      apply(await banOwnerHoneypotIp(ip, reasons[ip] || "", csrfToken));
      notifySuccess(t("honeypot.banned", { ip }), TOAST_KEY);
    } catch (cause) {
      notifyError(cause instanceof Error ? cause.message : t("honeypot.banFailed"), TOAST_KEY);
    } finally {
      setBusy(null);
    }
  };

  const unban = async (ip: string) => {
    if (busy) return;
    setBusy(`unban:${ip}`);
    notifyLoading(t("honeypot.unbanning", { ip }), TOAST_KEY);
    try {
      apply(await unbanOwnerHoneypotIp(ip, csrfToken));
      notifySuccess(t("honeypot.unbanned", { ip }), TOAST_KEY);
    } catch (cause) {
      notifyError(cause instanceof Error ? cause.message : t("honeypot.unbanFailed"), TOAST_KEY);
    } finally {
      setBusy(null);
    }
  };

  const save = async (overrides: Partial<Draft> = {}) => {
    if (!draft || busy) return;
    const next = { ...draft, ...overrides };
    const threshold = Number(next.threshold);
    const windowSeconds = Number(next.window_seconds);
    const cooldownSeconds = Number(next.cooldown_seconds);
    if (![threshold, windowSeconds, cooldownSeconds].every(Number.isFinite)) {
      notifyError(t("honeypot.settingsNumbers"), TOAST_KEY);
      return;
    }
    setBusy("settings");
    notifyLoading(t("honeypot.saving"), TOAST_KEY);
    try {
      apply(await saveOwnerHoneypotSettings({
        enabled: next.enabled,
        threshold,
        window_seconds: windowSeconds,
        cooldown_seconds: cooldownSeconds,
        records_enabled: next.records_enabled,
      }, csrfToken));
      notifySuccess(t("honeypot.saved"), TOAST_KEY);
    } catch (cause) {
      notifyError(cause instanceof Error ? cause.message : t("honeypot.saveFailed"), TOAST_KEY);
    } finally {
      setBusy(null);
    }
  };

  const copyDetails = useCallback(async (hit: HoneypotHit) => {
    try {
      await navigator.clipboard.writeText(hitDetails(hit));
      notifySuccess(t("honeypot.copied"), TOAST_KEY);
    } catch {
      notifyError(t("honeypot.copyFailed"), TOAST_KEY);
    }
  }, [t]);

  const deleteRecords = useCallback(async (hit: HoneypotHit) => {
    if (busy) return;
    if (!window.confirm(t("honeypot.deleteConfirm", { ip: hit.ip }))) return;
    setBusy(`delete:${hit.ip}`);
    notifyLoading(t("honeypot.deleting", { ip: hit.ip }), TOAST_KEY);
    try {
      const payload = await deleteOwnerHoneypotRecords(hit.ip, csrfToken);
      apply(payload);
      notifySuccess(t("honeypot.deleted", { count: payload.deleted ?? 0, ip: hit.ip }), TOAST_KEY);
    } catch (cause) {
      notifyError(cause instanceof Error ? cause.message : t("honeypot.deleteFailed"), TOAST_KEY);
    } finally {
      setBusy(null);
    }
  }, [apply, busy, csrfToken, t]);

  // A hit card answers the site's context menu with what can be done to the
  // address it holds. Registered here because the menu is mounted above every
  // page and cannot read this tab's hits on its own.
  useEffect(() => registerContextMenuExtras((target) => {
    const card = target.closest<HTMLElement>("[data-honeypot-ip]");
    const ip = card?.dataset.honeypotIp;
    if (!ip) return null;
    const hit = (data?.hits ?? []).find((row) => row.ip === ip);
    if (!hit) return null;
    return [
      {
        key: "honeypot-copy-details",
        label: t("honeypot.menuCopy"),
        icon: "copy",
        action: () => void copyDetails(hit),
      },
      {
        key: "honeypot-view-records",
        label: t("honeypot.menuRecords"),
        icon: "file",
        action: () => setRecordsIp(hit.ip),
      },
      {
        key: "honeypot-delete-records",
        label: t("honeypot.menuDelete"),
        icon: "trash",
        action: () => void deleteRecords(hit),
      },
    ];
  }), [copyDetails, data, deleteRecords, t]);

  if (loading && !data) {
    return <div className="honeypot-view"><LoadingCard message={t("honeypot.loading")} /></div>;
  }

  const settings = data?.settings;
  const scanners = data?.scanners ?? [];
  const scannerHits = scanners.reduce((sum, row) => sum + row.hits, 0);
  const changed = Boolean(draft && settings && (
    draft.enabled !== settings.enabled
    || Number(draft.threshold) !== settings.threshold
    || Number(draft.window_seconds) !== settings.window_seconds
    || Number(draft.cooldown_seconds) !== settings.cooldown_seconds
  ));

  return (
    <div className="honeypot-view">
      <header className="staff-guilds-heading">
        <div>
          <span className="panel-kicker">{t("honeypot.kicker")}</span>
          <h2>{t("honeypot.title")}</h2>
          <p>{t("honeypot.body")}</p>
        </div>
        <div className="staff-guild-count">
          <strong>{formatNumber(data?.totals.addresses ?? 0)}</strong>
          <span>{t("honeypot.addresses")}</span>
        </div>
      </header>

      {error && <div className="notice warning" role="alert">{error}</div>}

      <div className="honeypot-metrics">
        <div>
          <span className="panel-kicker">{t("honeypot.metricHits")}</span>
          <strong>{formatNumber(data?.totals.hits ?? 0)}</strong>
          <small>{t("honeypot.metricHitsHint")}</small>
        </div>
        <div>
          <span className="panel-kicker">{t("honeypot.metricAddresses")}</span>
          <strong>{formatNumber(data?.totals.addresses ?? 0)}</strong>
          <small>{t("honeypot.metricAddressesHint")}</small>
        </div>
        <div>
          <span className="panel-kicker">{t("honeypot.metricBans")}</span>
          <strong>{formatNumber(data?.totals.bans ?? 0)}</strong>
          <small>{t("honeypot.metricBansHint")}</small>
        </div>
        <div>
          <span className="panel-kicker">{t("honeypot.metricGuard")}</span>
          <strong>{t(settings?.enabled ? "honeypot.guardOn" : "honeypot.guardOff")}</strong>
          <small>{data?.storage === "mongodb"
            ? t("honeypot.storageDatabase")
            : data?.storage === "files"
              ? t("honeypot.storageLocal")
              : t("honeypot.storageUnavailable")}</small>
        </div>
      </div>

      <section className="staff-guild-card honeypot-guard">
        <div className="honeypot-section-head">
          <div>
            <span className="panel-kicker">{t("honeypot.guardKicker")}</span>
            <h3>{t("honeypot.guardTitle")}</h3>
            <p>{t("honeypot.guardBody")}</p>
          </div>
          <div className="honeypot-guard-switch">
            <span className={draft?.enabled ? "honeypot-chip is-on" : "honeypot-chip"}>
              {t(draft?.enabled ? "honeypot.guardOn" : "honeypot.guardOff")}
            </span>
            <Switch
              checked={draft?.enabled ?? false}
              onCheckedChange={(enabled) => setDraft((current) => current ? { ...current, enabled } : current)}
              aria-label={t("honeypot.guardToggle")}
              disabled={!draft || busy === "settings"}
            />
          </div>
        </div>

        <div className="honeypot-settings-grid">
          <label className="form-field">
            <span className="form-label">{t("honeypot.threshold")}</span>
            <input
              type="number"
              min={2}
              max={10000}
              value={draft?.threshold ?? ""}
              onChange={(event) => setDraft((current) => current ? { ...current, threshold: event.target.value } : current)}
              disabled={!draft || busy === "settings"}
            />
            <small>{t("honeypot.thresholdHint")}</small>
          </label>
          <label className="form-field">
            <span className="form-label">{t("honeypot.window")}</span>
            <input
              type="number"
              min={30}
              max={86400}
              value={draft?.window_seconds ?? ""}
              onChange={(event) => setDraft((current) => current ? { ...current, window_seconds: event.target.value } : current)}
              disabled={!draft || busy === "settings"}
            />
            <small>{t("honeypot.windowHint", { duration: duration(Number(draft?.window_seconds) || 300) })}</small>
          </label>
          <label className="form-field">
            <span className="form-label">{t("honeypot.cooldown")}</span>
            <input
              type="number"
              min={60}
              max={2592000}
              value={draft?.cooldown_seconds ?? ""}
              onChange={(event) => setDraft((current) => current ? { ...current, cooldown_seconds: event.target.value } : current)}
              disabled={!draft || busy === "settings"}
            />
            <small>{t("honeypot.cooldownHint", { duration: duration(Number(draft?.cooldown_seconds) || 86400) })}</small>
          </label>
        </div>

        <div className="honeypot-actions">
          <span>{t("honeypot.guardScope")}</span>
          <button
            type="button"
            className="button button-primary button-small"
            onClick={() => void save()}
            disabled={!draft || !changed || busy === "settings"}
          >
            {busy === "settings" ? t("honeypot.saving") : t("honeypot.save")}
          </button>
        </div>
      </section>

      <section className="staff-guild-card honeypot-records">
        <div className="honeypot-section-head">
          <div>
            <span className="panel-kicker">{t("honeypot.recordsKicker")}</span>
            <h3>{t("honeypot.recordsSectionTitle")}</h3>
            <p>{t("honeypot.recordsSectionBody")}</p>
          </div>
          <div className="honeypot-guard-switch">
            <span className={draft?.records_enabled ? "honeypot-chip is-on" : "honeypot-chip"}>
              {t(draft?.records_enabled ? "honeypot.recordsOn" : "honeypot.recordsOff")}
            </span>
            <Switch
              checked={draft?.records_enabled ?? true}
              onCheckedChange={(records_enabled) => void save({ records_enabled })}
              aria-label={t("honeypot.recordsToggle")}
              disabled={!draft || busy === "settings"}
            />
          </div>
        </div>
        <div className="honeypot-record-stats">
          <span>{t("honeypot.recordsFile", { file: data?.records?.file ?? "request_records.jsonl" })}</span>
          <span>
            {t("honeypot.recordsSize", {
              size: fileSize(data?.records?.bytes ?? 0),
              max: fileSize(data?.records?.max_bytes ?? 0),
            })}
          </span>
          <span>{t("honeypot.recordsHint")}</span>
        </div>
      </section>

      <section className="staff-guild-card honeypot-hits">
        <div className="honeypot-section-head">
          <div>
            <span className="panel-kicker">{t("honeypot.hitsKicker")}</span>
            <h3>{t("honeypot.hitsTitle")}</h3>
            <p>{t("honeypot.hitsBody")}</p>
          </div>
          <button type="button" className="button button-muted button-small" onClick={() => void load(true)} disabled={loading}>
            <Icon name="refresh" /> {t("honeypot.refresh")}
          </button>
        </div>

        {!!scanners.length && (
          <AnimatedDetails className="honeypot-scanners">
            <summary>
              <Icon name="chevron" className="honeypot-caret" />
              <span>{t("honeypot.scannersTitle")}</span>
              <span className="honeypot-hit-count">{t("honeypot.scannersCount", { count: scannerHits })}</span>
            </summary>
            <div className="honeypot-scanners-body">
              <p className="honeypot-scanners-note">{t("honeypot.scannersBody")}</p>
              <div className="honeypot-scanner-list">
                {scanners.map((scanner) => (
                  <article className="honeypot-scanner" key={scanner.scanner}>
                    <div className="honeypot-hit-top">
                      <code>{scanner.scanner}</code>
                      <span className="honeypot-chip">{t("honeypot.scannersGrouped")}</span>
                      <span className="honeypot-hit-count">{t("honeypot.hitCount", { count: scanner.hits })}</span>
                    </div>
                    <div className="honeypot-hit-meta">
                      <span><strong>{scanner.last_method}</strong> <code>{scanner.last_path}</code></span>
                      <span>{t("honeypot.scannerSources", { count: scanner.source_count })}</span>
                      <span>{when(scanner.last_seen)}</span>
                    </div>
                    {scanner.last_user_agent && (
                      <AnimatedDetails className="honeypot-hit-agent">
                        <summary>
                          {t("honeypot.userAgent")}
                          <Icon name="chevron" className="honeypot-caret" />
                        </summary>
                        <code>{scanner.last_user_agent}</code>
                      </AnimatedDetails>
                    )}
                  </article>
                ))}
              </div>
            </div>
          </AnimatedDetails>
        )}

        {!data?.hits.length && !scanners.length ? (
          <div className="honeypot-empty">
            <Icon name="shield" />
            <p>{t("honeypot.empty")}</p>
          </div>
        ) : (
          <div className="honeypot-hit-list">
            {(data?.hits ?? []).map((hit) => (
              <article
                className={hit.banned ? "honeypot-hit is-banned" : "honeypot-hit"}
                key={hit.ip}
                data-honeypot-ip={hit.ip}
              >
                <div className="honeypot-hit-top">
                  <code>{hit.ip}</code>
                  {hit.banned && <span className="honeypot-chip is-danger">{t("honeypot.bannedChip")}</span>}
                  {hit.bannable === false && <span className="honeypot-chip">{t("honeypot.internal")}</span>}
                  <span className="honeypot-hit-count">{t("honeypot.hitCount", { count: hit.hits })}</span>
                </div>
                <div className="honeypot-hit-meta">
                  <span><strong>{hit.last_method}</strong> <code>{hit.last_path}</code></span>
                  <span>{hit.last_host || t("honeypot.unknownHost")}</span>
                  <span>{when(hit.last_seen)}</span>
                </div>
                {hit.last_user_agent && (
                  <AnimatedDetails className="honeypot-hit-agent">
                    <summary>
                      {t("honeypot.userAgent")}
                      <Icon name="chevron" className="honeypot-caret" />
                    </summary>
                    <code>{hit.last_user_agent}</code>
                  </AnimatedDetails>
                )}
                <div className="honeypot-hit-actions">
                  {hit.banned ? (
                    <button
                      type="button"
                      className="button button-muted button-small"
                      onClick={() => void unban(hit.ip)}
                      disabled={busy === `unban:${hit.ip}`}
                    >
                      {t("honeypot.unban")}
                    </button>
                  ) : hit.bannable === false ? (
                    <span className="honeypot-internal-note">{t("honeypot.internalHint")}</span>
                  ) : (
                    <>
                      <input
                        type="text"
                        value={reasons[hit.ip] || ""}
                        maxLength={500}
                        placeholder={t("honeypot.reasonPlaceholder")}
                        aria-label={t("honeypot.reasonAria", { ip: hit.ip })}
                        onChange={(event) => setReasons((current) => ({ ...current, [hit.ip]: event.target.value }))}
                        disabled={busy === `ban:${hit.ip}`}
                      />
                      <button
                        type="button"
                        className="button button-danger button-small"
                        onClick={() => void ban(hit.ip)}
                        disabled={busy === `ban:${hit.ip}`}
                      >
                        {t("honeypot.ban")}
                      </button>
                    </>
                  )}
                </div>
              </article>
            ))}
          </div>
        )}

        {data?.bans.length ? (
          <div className="honeypot-bans">
            <h4>{t("honeypot.bansTitle")}</h4>
            <div className="honeypot-ban-list">
              {data.bans.map((ban) => (
                <div className="honeypot-ban" key={ban.ip}>
                  <div>
                    <code>{ban.ip}</code>
                    <span>{ban.reason}</span>
                  </div>
                  <small>
                    {ban.expires_at
                      ? t("honeypot.expiresAt", { time: when(ban.expires_at) })
                      : t("honeypot.permanent")}
                    {" · "}
                    {ban.source === "autoban" ? t("honeypot.autoban") : t("honeypot.manualBan")}
                  </small>
                  <button
                    type="button"
                    className="button button-muted button-small"
                    onClick={() => void unban(ban.ip)}
                    disabled={busy === `unban:${ban.ip}`}
                  >
                    {t("honeypot.unban")}
                  </button>
                </div>
              ))}
            </div>
          </div>
        ) : null}
      </section>

      {recordsIp && <HoneypotRecordDialog ip={recordsIp} onClose={() => setRecordsIp(null)} />}
    </div>
  );
}
