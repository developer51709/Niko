import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import {
  deleteDeveloperApplication,
  getDeveloperApplications,
  getDeveloperKeys,
  getDeveloperLogs,
  testDeveloperWebhook,
  updateDeveloperWebhook,
} from "../../api";
import { DeveloperDocsLink } from "../DeveloperDocsLink";
import { Icon } from "../Icon";
import { ConfirmDialog } from "../dashboard/ConfirmDialog";
import { StatCard } from "../dashboard/DashboardViews";
import { Field } from "../dashboard/FormField";
import { SectionTitle } from "../dashboard/SectionTitle";
import { SettingCard, SettingCards } from "../dashboard/SettingCards";
import { Switch } from "../dashboard/Switch";
import { developerPortalPath, navigate, type DeveloperApplicationPage } from "../../router";
import type {
  AuthStatus,
  DeveloperApplication,
  DeveloperApplicationList,
  DeveloperKey,
  DeveloperMe,
  DeveloperUsageEntry,
} from "../../types";
import { notifyError, notifySuccess } from "../../utils/toast";
import { ApplicationStatus, ScopeChips } from "./DeveloperApplicationsView";
import { DeveloperPage } from "./DeveloperLayout";

function when(timestamp: number | null | undefined) {
  if (!timestamp) return "—";
  return new Date(timestamp * 1000).toLocaleString();
}

/** What a set of usage rows adds up to, for the analytics page. */
function summarise(entries: DeveloperUsageEntry[]) {
  const latencies = entries.map((entry) => entry.latency_ms).sort((left, right) => left - right);
  const total = entries.length;
  const errors = entries.filter((entry) => entry.status >= 400).length;
  const average = total ? Math.round(latencies.reduce((sum, value) => sum + value, 0) / total) : 0;
  const p95 = total ? latencies[Math.min(total - 1, Math.ceil(total * 0.95) - 1)] : 0;

  const paths = new Map<string, { count: number; ms: number }>();
  const scopes = new Map<string, number>();
  for (const entry of entries) {
    const path = `${entry.method} ${entry.path.replace(/^\/api/, "")}`;
    const current = paths.get(path) || { count: 0, ms: 0 };
    paths.set(path, { count: current.count + 1, ms: current.ms + entry.latency_ms });
    const scope = entry.scope || "(key default)";
    scopes.set(scope, (scopes.get(scope) || 0) + 1);
  }

  const rank = (values: Map<string, { count: number; ms: number }>) =>
    [...values.entries()]
      .map(([label, value]) => ({ label, count: value.count, average: Math.round(value.ms / value.count) }))
      .sort((left, right) => right.count - left.count)
      .slice(0, 6);

  return {
    total,
    errors,
    successRate: total ? Math.round(((total - errors) / total) * 100) : 0,
    average,
    p95,
    paths: rank(paths),
    scopes: [...scopes.entries()]
      .map(([label, count]) => ({ label, count }))
      .sort((left, right) => right.count - left.count)
      .slice(0, 6),
  };
}

/** Event delivery settings for one application, unchanged from the portal's shared form. */
function WebhookEditor({
  application,
  csrfToken,
  developerScopes,
  availableEvents,
  onSaved,
}: {
  application: DeveloperApplication;
  csrfToken?: string;
  developerScopes: string[];
  availableEvents: DeveloperApplicationList["events"];
  onSaved: (updated: DeveloperApplication) => void;
}) {
  const [url, setUrl] = useState(application.webhook.url || "");
  const [enabled, setEnabled] = useState(Boolean(application.webhook.enabled));
  const [events, setEvents] = useState<string[]>(application.webhook.events || []);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const canReceiveEvents = application.approved_scopes.includes("warns:read") && developerScopes.includes("warns:read");

  const save = async () => {
    if (!csrfToken || saving) return;
    setSaving(true);
    try {
      const result = await updateDeveloperWebhook(application.id, { url, enabled, events }, csrfToken);
      onSaved({ ...application, webhook: result.webhook, webhook_configured: Boolean(result.webhook.url) });
      notifySuccess(result.webhook.enabled ? "Webhook delivery enabled." : "Webhook settings saved.", "developer-webhook");
    } catch (reason) {
      notifyError(reason instanceof Error ? reason.message : "The webhook could not be saved.", "developer-webhook");
    } finally {
      setSaving(false);
    }
  };

  const test = async () => {
    if (!csrfToken || testing) return;
    setTesting(true);
    try {
      const result = await testDeveloperWebhook(application.id, csrfToken);
      notifySuccess(`Test event delivered (HTTP ${result.status ?? "ok"}).`, "developer-webhook");
    } catch (reason) {
      notifyError(reason instanceof Error ? reason.message : "The test event could not be delivered.", "developer-webhook");
    } finally {
      setTesting(false);
    }
  };

  const toggleEvent = (event: string) => {
    setEvents((current) => current.includes(event) ? current.filter((item) => item !== event) : [...current, event]);
  };

  const copySecret = async () => {
    if (!application.webhook.secret) return;
    try {
      await navigator.clipboard.writeText(application.webhook.secret);
      notifySuccess("Webhook signing secret copied.", "developer-webhook");
    } catch {
      notifyError("The browser blocked clipboard access. Select the secret and copy it manually.", "developer-webhook");
    }
  };

  return (
    <>
      <SectionTitle
        label="Event delivery"
        title="Bot webhook"
        detail="Niko sends only events from guilds where this bot and Niko are both members. Verify X-Niko-Signature before trusting a delivery."
        icon="terminal"
        action={<span className={`developer-status${enabled ? "" : " is-off"}`}>{enabled ? "Enabled" : "Off"}</span>}
      />
      {!canReceiveEvents ? <p className="setting-note" role="status"><strong>Warnings read is not available.</strong> Ask the owner to approve <code>warns:read</code> for this application and restore the same permission on your developer account before enabling warning events.</p> : null}
      <Field label="HTTPS endpoint" hint="The URL that receives signed POST requests from Niko.">
        <input value={url} placeholder="https://api.yourbot.dev/niko/events" onChange={(event) => setUrl(event.target.value)} />
      </Field>
      <Field label="Events" hint="Choose the event types this endpoint should receive.">
        <SettingCards className="developer-event-picker">
          {availableEvents.map((event) => (
            <SettingCard
              key={event.key}
              title={event.label}
              hint={event.description}
              action={<Switch size="sm" checked={events.includes(event.key)} onCheckedChange={() => toggleEvent(event.key)} aria-label={`${event.label} webhook event`} />}
            />
          ))}
        </SettingCards>
      </Field>
      <SettingCards>
        <SettingCard title="Enable deliveries" hint="Keep the endpoint saved while temporarily pausing event delivery." action={<Switch checked={enabled} onCheckedChange={setEnabled} aria-label="Enable webhook deliveries" />} />
      </SettingCards>
      <div className="setting-footer">
        <span role="status">The signing secret stays the same until the webhook is recreated.</span>
        <div className="developer-webhook-actions">
          <button className="button button-muted button-small" onClick={test} disabled={testing || !url.trim()}>{testing ? "Sending…" : "Send test event"}</button>
          <button className="button button-primary button-small" onClick={save} disabled={saving || !canReceiveEvents || (enabled && !url.trim())}>{saving ? "Saving…" : "Save webhook"}</button>
        </div>
      </div>
      {application.webhook.secret ? (
        <div className="developer-webhook-secret">
          <div><span>Signing secret</span><small>Use this to verify every delivery.</small></div>
          <code>{application.webhook.secret}</code>
          <button className="button button-small button-muted" onClick={copySecret}><Icon name="copy" /> Copy</button>
        </div>
      ) : null}
      <div className="developer-webhook-delivery">
        <span>Last delivery: {when(application.webhook.last_delivery_at)}</span>
        <span>{application.webhook.last_delivery_status ? `HTTP ${application.webhook.last_delivery_status}` : "No response yet"}</span>
        {application.webhook.last_delivery_error ? <span className="developer-webhook-error">{application.webhook.last_delivery_error}</span> : null}
      </div>
    </>
  );
}

/**
 * One registered application's own workspace.
 *
 * The applications list is an index: it shows a summary card per application and
 * opens this view, which carries the application's sidebar pages — overview,
 * settings, analytics and logs — instead of stacking every control into the
 * list. Analytics and logs are read from the developer's recent usage rows,
 * narrowed to the keys bound to this application, so an app-bound key is what
 * makes them meaningful.
 */
export function DeveloperApplicationView({
  applicationId,
  page,
  auth,
  me,
}: {
  applicationId: string;
  page: DeveloperApplicationPage;
  auth: AuthStatus;
  me: DeveloperMe;
}) {
  const [applications, setApplications] = useState<DeveloperApplication[]>([]);
  const [events, setEvents] = useState<DeveloperApplicationList["events"]>([]);
  const [keys, setKeys] = useState<DeveloperKey[]>([]);
  const [logs, setLogs] = useState<DeveloperUsageEntry[]>([]);
  const [logsFailed, setLogsFailed] = useState(false);
  const [loading, setLoading] = useState(true);
  const [removing, setRemoving] = useState(false);
  const [confirmRemove, setConfirmRemove] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [list, keyList] = await Promise.all([getDeveloperApplications(), getDeveloperKeys()]);
      setApplications(list.applications);
      setEvents(list.events);
      setKeys(keyList.keys);
    } catch (reason) {
      notifyError(reason instanceof Error ? reason.message : "The application could not be loaded.", "developer-application");
    } finally {
      setLoading(false);
    }
    setLogsFailed(false);
    try {
      setLogs((await getDeveloperLogs()).entries);
    } catch {
      // Analytics and logs are secondary: the page still renders without them.
      setLogs([]);
      setLogsFailed(true);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  const application = applications.find((item) => item.id === applicationId) || null;
  const appKeys = useMemo(() => keys.filter((key) => key.application_id === applicationId), [keys, applicationId]);
  const appLogs = useMemo(() => {
    const keyIds = new Set(appKeys.map((key) => key.id));
    return logs.filter((entry) => keyIds.has(entry.key_id));
  }, [logs, appKeys]);
  const analytics = useMemo(() => summarise(appLogs), [appLogs]);

  const remove = async () => {
    if (!auth.csrf_token || removing) return;
    setRemoving(true);
    try {
      await deleteDeveloperApplication(applicationId, auth.csrf_token);
      setConfirmRemove(false);
      notifySuccess("Denied application removed.", "developer-application");
      navigate(developerPortalPath("applications"));
    } catch (reason) {
      notifyError(reason instanceof Error ? reason.message : "The application could not be removed.", "developer-application");
    } finally {
      setRemoving(false);
    }
  };

  const actions = (
    <>
      <button className="button button-muted button-small" onClick={() => navigate(developerPortalPath("applications"))}>
        <Icon name="arrow" /> Applications
      </button>
      <button className="button button-muted button-small" onClick={load} disabled={loading}>
        <Icon name="refresh" /> Refresh
      </button>
    </>
  );

  if (loading && !application) {
    return <div className="settings-stack developer-settings-stack"><div className="empty-state">Loading application…</div></div>;
  }

  if (!application) {
    return (
      <DeveloperPage
        eyebrow="Application"
        title="Application not found."
        text="It may have been removed, or it belongs to another developer account."
        actions={actions}
      >
        <section className="dash-panel settings-panel">
          <div className="empty-state">Open the applications list to pick one of your registered bots.</div>
        </section>
      </DeveloperPage>
    );
  }

  const identity = (
    <div className="developer-application-identity developer-app-hero">
      {application.bot_avatar_url ? <img src={application.bot_avatar_url} alt="" /> : <span className="developer-avatar-fallback">{application.name.slice(0, 1).toUpperCase()}</span>}
      <div>
        <strong>{application.name}</strong>
        <small>{application.bot_username ? `@${application.bot_username} · ` : ""}{application.bot_user_id}</small>
      </div>
      <ApplicationStatus status={application.status} />
    </div>
  );

  const facts = (
    <div className="developer-application-meta">
      <span>Submitted {when(application.submitted_at)}</span>
      <span>{application.status === "approved" ? `Approved ${when(application.reviewed_at)}` : application.status === "denied" ? `Reviewed ${when(application.reviewed_at)}` : "Waiting for owner review"}</span>
      <span>{application.shared_guild_count || 0} shared guilds</span>
      {application.screenshot ? <a href={application.screenshot.url} target="_blank" rel="noreferrer">View verification screenshot <Icon name="external" size={12} /></a> : null}
    </div>
  );

  const header = page === "settings"
    ? { eyebrow: "Application settings", text: "Event delivery and the application's lifecycle. Permissions are decided by the owner during review." }
    : page === "analytics"
      ? { eyebrow: "Application analytics", text: "What this application's app-bound keys asked for recently, read from the portal's request log." }
      : page === "logs"
        ? { eyebrow: "Application logs", text: "Every request made with a key bound to this application, newest first." }
        : { eyebrow: "Application", text: application.description || "No description provided." };

  let body: ReactNode;
  if (page === "settings") {
    body = (
      <>
        <section className="dash-panel settings-panel">
          {identity}
          {facts}
        </section>

        {application.status === "approved" ? (
          <section className="dash-panel settings-panel">
            <WebhookEditor
              application={application}
              csrfToken={auth.csrf_token}
              developerScopes={me.access.scopes}
              availableEvents={events}
              onSaved={(updated) => setApplications((current) => current.map((item) => item.id === updated.id ? updated : item))}
            />
          </section>
        ) : (
          <section className="dash-panel settings-panel">
            <SectionTitle label="Event delivery" title="Webhook" detail="Signed warning events are only available to approved applications." icon="terminal" />
            <div className="empty-state">Webhook settings unlock when the owner approves this application.</div>
          </section>
        )}

        {application.status === "denied" ? (
          <section className="dash-panel settings-panel">
            <SectionTitle label="Danger zone" title="Remove application" detail="Removing a denied application frees its bot ID so you can submit a corrected version." icon="shield" />
            <div className="setting-footer">
              <span role="status">This only removes the submission; no API key is affected.</span>
              <button className="button button-small developer-danger" onClick={() => setConfirmRemove(true)} disabled={removing}>Remove application</button>
            </div>
          </section>
        ) : null}

        <ConfirmDialog
          open={confirmRemove}
          title="Remove application"
          body={`${application.name} and its review history will be deleted. You can submit the same bot ID again with a corrected screenshot.`}
          confirmLabel="Remove application"
          cancelLabel="Cancel"
          danger
          busy={removing}
          onConfirm={remove}
          onCancel={() => setConfirmRemove(false)}
        />
      </>
    );
  } else if (page === "analytics") {
    body = (
      <>
        {logsFailed ? <div className="notice warning" role="alert">Recent usage could not be loaded, so these figures may be incomplete.</div> : null}
        {!analytics ? (
          <section className="dash-panel settings-panel">
            <SectionTitle label="No traffic yet" title="Analytics" detail="Figures appear once a key bound to this application makes its first request." icon="chart" />
            <div className="empty-state">
              Create an <DeveloperDocsLink to="/dashboard/developer/keys">app-bound API key</DeveloperDocsLink> for this application, then call the API with it.
            </div>
          </section>
        ) : (
          <>
            <div className="dash-stats developer-overview-stats">
              <StatCard label="Requests" value={String(analytics.total)} note="In the recent request log" />
              <StatCard label="Success rate" value={`${analytics.successRate}%`} note={`${analytics.errors} error${analytics.errors === 1 ? "" : "s"} recorded`} />
              <StatCard label="Average latency" value={`${analytics.average} ms`} note={`95th percentile ${analytics.p95} ms`} />
            </div>

            <section className="dash-panel settings-panel">
              <SectionTitle label="Traffic" title="Busiest endpoints" detail="Where this application spends its requests, newest log window only." icon="chart" />
              <div className="developer-analytics-list">
                {analytics.paths.map((row) => (
                  <div key={row.label} className="developer-analytics-row">
                    <code>{row.label}</code>
                    <span className="developer-analytics-bar" aria-hidden="true"><i style={{ width: `${Math.round((row.count / analytics.total) * 100)}%` }} /></span>
                    <span className="developer-analytics-value">{row.count} · {row.average} ms</span>
                  </div>
                ))}
              </div>
            </section>

            <section className="dash-panel settings-panel">
              <SectionTitle label="Permissions" title="Requests by scope" detail="Which granted scope each request was made under." icon="lock" />
              <div className="developer-analytics-list">
                {analytics.scopes.map((row) => (
                  <div key={row.label} className="developer-analytics-row">
                    <code>{row.label}</code>
                    <span className="developer-analytics-bar" aria-hidden="true"><i style={{ width: `${Math.round((row.count / analytics.total) * 100)}%` }} /></span>
                    <span className="developer-analytics-value">{row.count}</span>
                  </div>
                ))}
              </div>
            </section>
          </>
        )}
      </>
    );
  } else if (page === "logs") {
    body = (
      <section className="dash-panel settings-panel">
        <SectionTitle label="Request history" title={`${appLogs.length} recent`} detail="Secrets and query strings are never logged." icon="terminal" />
        {logsFailed ? <div className="notice warning" role="alert">The request log could not be loaded.</div> : appLogs.length === 0 ? (
          <div className="empty-state">No requests have been made with this application's keys yet.</div>
        ) : (
          <div className="developer-table-wrap">
            <table className="developer-table">
              <thead><tr><th>Time</th><th>Key</th><th>Request</th><th>Scope</th><th>Status</th><th>Latency</th></tr></thead>
              <tbody>{appLogs.map((entry) => (
                <tr key={entry.id}>
                  <td data-label="Time">{when(entry.at)}</td>
                  <td data-label="Key"><strong>{entry.key_name}</strong><code>{entry.key_prefix}…</code></td>
                  <td data-label="Request"><code>{entry.method} {entry.path.replace(/^\/api/, "")}</code></td>
                  <td data-label="Scope"><code>{entry.scope || "—"}</code></td>
                  <td data-label="Status"><span className={`developer-status${entry.status >= 400 ? " is-error" : ""}`}>{entry.status}</span></td>
                  <td data-label="Latency">{entry.latency_ms} ms</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        )}
      </section>
    );
  } else {
    body = (
      <>
        <div className="dash-stats developer-overview-stats">
          <StatCard label="Status" value={application.status === "approved" ? "Approved" : application.status === "pending" ? "In review" : "Denied"} note={application.status === "approved" ? "Scopes below are granted" : "Waiting on the owner"} />
          <StatCard label="App-bound keys" value={String(appKeys.filter((key) => !key.revoked_at).length)} note={appKeys.length ? "Bound to this bot" : "None created yet"} />
          <StatCard label="Requests" value={String(appLogs.length)} note="In the recent request log" />
        </div>

        <section className="dash-panel settings-panel">
          <SectionTitle label="Identity" title="Bot account" detail="The Discord identity the owner verified during review." icon="terminal" />
          {identity}
          {facts}
        </section>

        <section className="dash-panel settings-panel">
          <SectionTitle label="Permissions" title="Granted scopes" detail="An app-bound key can only use the scopes both this application and your developer account hold." icon="lock" />
          <div className="developer-application-scope-row">
            <div><span className="developer-application-label">Requested</span><ScopeChips scopes={application.requested_scopes} /></div>
            {application.status === "approved" ? <div><span className="developer-application-label">Approved</span><ScopeChips scopes={application.approved_scopes} /></div> : null}
          </div>
          {application.review_note ? <div className="developer-appeal-note"><span>Owner note</span>{application.review_note}</div> : null}
        </section>
      </>
    );
  }

  return (
    <DeveloperPage eyebrow={header.eyebrow} title={application.name} text={header.text} actions={actions}>
      {body}
    </DeveloperPage>
  );
}
