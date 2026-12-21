import { useEffect, useState } from "react";
import {
  ApiError,
  createGuildBackup,
  deleteBackup,
  getBackups,
  getGuildEconomy,
  refreshBackup,
  restoreBackup,
} from "../../api";
import type { BackupRestoreReport, BackupSummary, BackupsResponse, Guild, ServerBackup } from "../../types";
import { useStrings } from "../../i18n";
import { navigate } from "../../router";
import { notifyError, notifyLoading, notifySuccess } from "../../utils/toast";
import { Icon } from "../Icon";
import { ConfirmDialog } from "./ConfirmDialog";
import { DashHeading } from "./DashboardViews";
import { Field } from "./FormField";
import { Select } from "./Select";

function formatStamp(value?: string) {
  if (!value) return "";
  const iso = value.includes("T") ? value : value.replace(" ", "T");
  const parsed = new Date(iso.endsWith("Z") ? iso : `${iso}Z`);
  return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleString();
}

function emptySummary(): BackupSummary {
  return { roles: 0, channels: 0, emojis: 0, stickers: 0, documents: 0, collections: [], skipped: 0 };
}

/**
 * Server backups for Niko Premium.
 *
 * Creating and updating backups is the premium perk. Restoring (and deleting)
 * a backup is never gated, so an owner whose server was deleted, nuked, or
 * taken over can rebuild from the last snapshot without buying a new term.
 */
export function BackupsView({
  guildId,
  guilds,
  csrfToken,
}: {
  guildId?: string;
  guilds: Guild[];
  csrfToken?: string;
}) {
  const { t } = useStrings("dashboard");
  const [data, setData] = useState<BackupsResponse | null>(null);
  const [premiumByGuild, setPremiumByGuild] = useState<Record<string, boolean>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [label, setLabel] = useState("");
  const [creating, setCreating] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<ServerBackup | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [restoreTarget, setRestoreTarget] = useState<ServerBackup | null>(null);
  const [targetGuildId, setTargetGuildId] = useState("");
  const [restoring, setRestoring] = useState(false);
  const [report, setReport] = useState<BackupRestoreReport | null>(null);

  const reload = () => setAttempt((value) => value + 1);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    getBackups()
      .then(async (backups) => {
        if (!active) return;
        setData(backups);
        // Premium state is needed for creating a new backup of the current
        // server and for updating any backup whose original server is still
        // available. Each read is best-effort; the fallback is the list the
        // API already returned.
        const ids = new Set<string>();
        if (guildId) ids.add(guildId);
        backups.backups.forEach((backup) => {
          if (backup.guild_installed !== false) ids.add(backup.guild_id);
        });
        const entries = await Promise.all(
          Array.from(ids).map((id) =>
            getGuildEconomy(id)
              .then((result) => [id, Boolean(result.premium?.active)] as const)
              .catch(() => [id, backups.premium_guild_ids.includes(id)] as const),
          ),
        );
        if (!active) return;
        setPremiumByGuild(Object.fromEntries(entries));
      })
      .catch((reason) => {
        if (active) setError(reason instanceof Error ? reason.message : t("backups.loadFailed"));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [guildId, attempt]);

  const create = () => {
    if (!guildId) return;
    setCreating(true);
    notifyLoading(t("backups.creating"), "backup-create");
    createGuildBackup(guildId, label.trim(), csrfToken)
      .then(() => {
        setCreating(false);
        setLabel("");
        notifySuccess(t("backups.created"), "backup-create");
        reload();
      })
      .catch((reason) => {
        setCreating(false);
        notifyError(reason instanceof Error ? reason.message : t("backups.createFailed"), "backup-create");
        if (reason instanceof ApiError && reason.status === 402) reload();
      });
  };

  const refreshOne = (backup: ServerBackup) => {
    setBusyId(backup.backup_id);
    const toastId = `backup-${backup.backup_id}`;
    notifyLoading(t("backups.updating"), toastId);
    refreshBackup(backup.backup_id, csrfToken)
      .then(() => {
        setBusyId(null);
        notifySuccess(t("backups.updatedToast"), toastId);
        reload();
      })
      .catch((reason) => {
        setBusyId(null);
        notifyError(reason instanceof Error ? reason.message : t("backups.updateFailed"), toastId);
      });
  };

  const remove = () => {
    if (!deleteTarget) return;
    setDeleting(true);
    deleteBackup(deleteTarget.backup_id, csrfToken)
      .then(() => {
        setDeleting(false);
        setDeleteTarget(null);
        notifySuccess(t("backups.deleted"), "backup-delete");
        reload();
      })
      .catch((reason) => {
        setDeleting(false);
        setDeleteTarget(null);
        notifyError(reason instanceof Error ? reason.message : t("backups.deleteFailed"), "backup-delete");
      });
  };

  const openRestore = (backup: ServerBackup) => {
    setRestoreTarget(backup);
    setTargetGuildId("");
    setReport(null);
  };

  const confirmRestore = () => {
    if (!restoreTarget || !targetGuildId) return;
    setRestoring(true);
    notifyLoading(t("backups.restoring"), "backup-restore");
    restoreBackup(restoreTarget.backup_id, targetGuildId, csrfToken)
      .then((result) => {
        setRestoring(false);
        setReport(result.report);
        setRestoreTarget(null);
        setTargetGuildId("");
        notifySuccess(t("backups.restoreDone"), "backup-restore");
        reload();
      })
      .catch((reason) => {
        setRestoring(false);
        notifyError(reason instanceof Error ? reason.message : t("backups.restoreFailed"), "backup-restore");
      });
  };

  if (loading) {
    return <div className="section-loading" role="status">{t("backups.loading")}</div>;
  }
  if (error || !data) {
    return (
      <>
        <DashHeading eyebrow={t("backups.eyebrow")} title={t("backups.title")} text={t("backups.text")} />
        <div className="inline-error" role="alert">
          <strong>{t("backups.loadFailed")}</strong>
          <span>{error}</span>
          <button type="button" className="button button-muted" onClick={reload}>{t("backups.retry")}</button>
        </div>
      </>
    );
  }

  const restoreGuilds = guilds.filter((guild) => guild.installed !== false);
  const targetOptions = restoreGuilds.map((guild) => ({ value: guild.id, label: guild.name }));
  const guildPremium = Boolean(guildId && premiumByGuild[guildId]);

  return (
    <>
      <DashHeading eyebrow={t("backups.eyebrow")} title={t("backups.title")} text={t("backups.text")} />

      <section className="dash-panel settings-panel backups-note">
        <div className="premium-banner-copy">
          <span className="panel-kicker">{t("backups.kicker")}</span>
          <strong>{t("backups.introTitle")}</strong>
          <p>{t("backups.introText")}</p>
          <p>{t("backups.restoreNote")}</p>
        </div>
      </section>

      {guildId && (
        guildPremium ? (
          <section className="dash-panel settings-panel">
            <div className="panel-heading settings-section-title">
              <div>
                <span className="panel-kicker">{t("backups.kicker")}</span>
                <h3>{t("backups.createTitle")}</h3>
                <p>{t("backups.createDetail")}</p>
              </div>
              <span className="panel-icon"><Icon name="shield" /></span>
            </div>
            <div className="form-grid">
              <Field label={t("backups.label")} hint={t("backups.labelHint")}>
                <input
                  type="text"
                  maxLength={60}
                  value={label}
                  placeholder={t("backups.labelPlaceholder")}
                  disabled={creating}
                  onChange={(event) => setLabel(event.target.value)}
                />
              </Field>
            </div>
            <div className="setting-footer">
              <span>{t("backups.premiumNote")}</span>
              <button type="button" className="button button-primary" disabled={creating} onClick={create}>
                {t(creating ? "backups.creating" : "backups.create")}
              </button>
            </div>
          </section>
        ) : (
          <section className="dash-panel settings-panel premium-banner">
            <div className="premium-banner-copy">
              <span className="panel-kicker">{t("backups.premiumLabel")}</span>
              <strong>{t("backups.premiumPerk")}</strong>
              <p>{t("backups.premiumUpsell")}</p>
            </div>
            <button
              type="button"
              className="button button-primary button-small"
              onClick={() => navigate(`/billing?guild=${guildId}`)}
            >
              {t("backups.upgrade")}
            </button>
          </section>
        )
      )}

      {restoreTarget && (
        <section className="dash-panel settings-panel restore-panel">
          <div className="panel-heading settings-section-title">
            <div>
              <span className="panel-kicker">{t("backups.restoreKicker")}</span>
              <h3>{t("backups.restoreTitle", { server: restoreTarget.guild_name || restoreTarget.guild_id })}</h3>
              <p>{t("backups.restoreDetail")}</p>
            </div>
            <span className="panel-icon"><Icon name="shield" /></span>
          </div>
          {restoreGuilds.length === 0 ? (
            <p className="backup-note">{t("backups.restoreNoTargets")}</p>
          ) : (
            <>
              <div className="form-grid">
                <Field label={t("backups.restoreTarget")} hint={t("backups.restoreTargetHint")}>
                  <Select
                    options={targetOptions}
                    value={targetGuildId}
                    onChange={setTargetGuildId}
                    placeholder={t("backups.restoreTargetPlaceholder")}
                    disabled={restoring}
                  />
                </Field>
              </div>
              <div className="backup-actions">
                <button
                  type="button"
                  className="button button-primary"
                  disabled={!targetGuildId || restoring}
                  onClick={confirmRestore}
                >
                  {t(restoring ? "backups.restoring" : "backups.restoreConfirm")}
                </button>
                <button
                  type="button"
                  className="button button-muted"
                  disabled={restoring}
                  onClick={() => {
                    setRestoreTarget(null);
                    setTargetGuildId("");
                  }}
                >
                  {t("backups.cancel")}
                </button>
              </div>
            </>
          )}
        </section>
      )}

      {report && (
        <section className="dash-panel settings-panel restore-report">
          <div className="panel-heading settings-section-title">
            <div>
              <span className="panel-kicker">{t("backups.reportKicker")}</span>
              <h3>{t("backups.reportTitle")}</h3>
              <p>{t("backups.reportDetail")}</p>
            </div>
            <span className="panel-icon"><Icon name="check" /></span>
          </div>
          <ul className="backup-report-list">
            <li>{t("backups.reportRoles", { count: report.roles_created, skipped: report.roles_skipped })}</li>
            <li>{t("backups.reportCategories", { count: report.categories_created })}</li>
            <li>{t("backups.reportChannels", { count: report.channels_created, skipped: report.channels_skipped })}</li>
            <li>{t("backups.reportEmojis", { count: report.emojis_created })}</li>
            <li>{t("backups.reportStickers", { count: report.stickers_created })}</li>
            <li>{t("backups.reportRecords", { count: report.records_restored })}</li>
            <li>{t(report.icon_restored ? "backups.reportIconRestored" : "backups.reportIconSkipped")}</li>
          </ul>
          {report.skipped.length > 0 && (
            <div className="backup-report-skipped">
              <strong>{t("backups.reportSkipped")}</strong>
              <ul>
                {report.skipped.map((item, index) => (
                  <li key={`${item.kind}-${item.name || index}`}>
                    {item.kind}{item.name ? ` · ${item.name}` : ""}{item.reason ? ` — ${item.reason}` : ""}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </section>
      )}

      {data.backups.length === 0 ? (
        <section className="dash-panel settings-panel">
          <strong>{t("backups.emptyTitle")}</strong>
          <p>{t("backups.emptyText")}</p>
        </section>
      ) : (
        <div className="backup-list">
          {data.backups.map((backup) => {
            const summary = backup.summary || emptySummary();
            const installed = backup.guild_installed !== false;
            const canUpdate = premiumByGuild[backup.guild_id] === true || data.premium_guild_ids.includes(backup.guild_id);
            return (
              <section key={backup.backup_id} className="dash-panel settings-panel backup-card">
                <div className="backup-card-head">
                  <div>
                    <span className="panel-kicker">{backup.label || t("backups.cardKicker")}</span>
                    <h3>{backup.guild_name || backup.guild_id}</h3>
                    <p>
                      {t("backups.updatedAt", { date: formatStamp(backup.updated_at) })}
                      {backup.created_at ? ` · ${t("backups.createdAt", { date: formatStamp(backup.created_at) })}` : ""}
                    </p>
                  </div>
                  <span className="panel-icon"><Icon name="shield" /></span>
                </div>
                <div className="backup-summary">
                  <span>{t("backups.roles")}: <strong>{summary.roles}</strong></span>
                  <span>{t("backups.channels")}: <strong>{summary.channels}</strong></span>
                  <span>{t("backups.emojis")}: <strong>{summary.emojis}</strong></span>
                  <span>{t("backups.stickers")}: <strong>{summary.stickers}</strong></span>
                  <span>{t("backups.records")}: <strong>{summary.documents}</strong></span>
                </div>
                {summary.skipped > 0 && (
                  <p className="backup-note">{t("backups.skipped", { count: summary.skipped })}</p>
                )}
                {!canUpdate && (
                  <p className="backup-note">{installed ? t("backups.updatesLocked") : t("backups.originalGone")}</p>
                )}
                <div className="backup-actions">
                  <button
                    type="button"
                    className="button button-muted"
                    disabled={busyId === backup.backup_id || restoring || !canUpdate || !installed}
                    onClick={() => refreshOne(backup)}
                  >
                    {t(busyId === backup.backup_id ? "backups.updating" : "backups.update")}
                  </button>
                  <button
                    type="button"
                    className="button button-primary"
                    disabled={restoring}
                    onClick={() => openRestore(backup)}
                  >
                    {t("backups.restore")}
                  </button>
                  <button
                    type="button"
                    className="button button-muted"
                    disabled={restoring}
                    onClick={() => setDeleteTarget(backup)}
                  >
                    {t("backups.delete")}
                  </button>
                </div>
              </section>
            );
          })}
        </div>
      )}

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        danger
        title={t("backups.deleteTitle")}
        body={t("backups.deleteBody", { server: deleteTarget?.guild_name || deleteTarget?.label || "" })}
        confirmLabel={t(deleting ? "backups.deleting" : "backups.deleteConfirm")}
        cancelLabel={t("backups.cancel")}
        busy={deleting}
        onConfirm={remove}
        onCancel={() => { if (!deleting) setDeleteTarget(null); }}
      />
    </>
  );
}
