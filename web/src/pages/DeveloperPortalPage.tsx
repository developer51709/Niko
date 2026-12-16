import { useCallback, useEffect, useMemo, useState } from "react";
import {
  acceptDeveloperPolicy,
  createDeveloperKey,
  deleteDeveloperKey,
  getAuth,
  getDeveloperAccess,
  getDeveloperAnalytics,
  getDeveloperApplications,
  getDeveloperKeys,
  getDeveloperLogs,
  getDeveloperMe,
  getStaffMe,
  grantDeveloperAccess,
  reviewDeveloperAppeal,
  revokeDeveloperAccess,
  revokeDeveloperKey,
  rotateDeveloperKey,
  updateDeveloperKey,
} from "../api";
import { AuthScreen, DiscordSignIn } from "../components/AuthScreen";
import { useBetaPopup, useBetaPopupValue } from "../components/BetaPopup";
import { ConfirmDialog } from "../components/dashboard/ConfirmDialog";
import { DashboardShell, type ShellTab } from "../components/dashboard/DashboardShell";
import { StatCard } from "../components/dashboard/DashboardViews";
import { Field } from "../components/dashboard/FormField";
import { SectionTitle } from "../components/dashboard/SectionTitle";
import { SettingCard, SettingCards } from "../components/dashboard/SettingCards";
import { Switch } from "../components/dashboard/Switch";
import { MemberAvatar } from "../components/dashboard/UserAvatar";
import { DeveloperApplicationView } from "../components/developer/DeveloperApplicationDetail";
import { DeveloperApplicationReviewView, DeveloperApplicationsView } from "../components/developer/DeveloperApplicationsView";
import { DeveloperPage, DeveloperScopePicker } from "../components/developer/DeveloperLayout";
import {
  DeveloperKeyDialog,
  DeveloperKeyMenu,
  DeveloperSecretDialog,
  type DeveloperKeyFormValues,
} from "../components/developer/DeveloperKeyDialogs";
import { DeveloperUsageAnalytics } from "../components/developer/DeveloperUsageAnalytics";
import { Icon } from "../components/Icon";
import { useStrings } from "../i18n";
import { useLiveResource } from "../hooks/useLiveResource";
import { formatNumber } from "../utils/format";
import { currentPath, dashboardServersPath, dashboardUserPath, developerApplicationPath, developerApplicationRoute, developerPortalPath, developerTabFromPath, navigate, publicPath, siteHref, type DeveloperApplicationPage } from "../router";
import type {
  AuthStatus,
  DeveloperAccessList,
  DeveloperApplication,
  DeveloperAppeal,
  DeveloperKey,
  DeveloperMe,
  DeveloperScope,
  DeveloperUsageEntry,
} from "../types";
import { notifyError, notifySuccess } from "../utils/toast";

type PortalTab = "overview" | "applications" | "keys" | "logs" | "review" | "access";

const PORTAL_TABS: ShellTab[] = [
  { id: "overview", label: "Overview", icon: "grid" },
  { id: "applications", label: "Applications", icon: "terminal" },
  { id: "keys", label: "API keys", icon: "lock" },
  { id: "logs", label: "Usage logs", icon: "chart" },
];

const OWNER_REVIEW_TAB: ShellTab = { id: "review", label: "Application review", icon: "shield" };
const OWNER_ACCESS_TAB: ShellTab = { id: "access", label: "Access management", icon: "users" };

// One registered application is its own workspace inside the portal, so its
// pages replace the portal's tabs in the sidebar while it is open.
const APPLICATION_TABS: ShellTab[] = [
  { id: "overview", label: "Overview", icon: "grid" },
  { id: "settings", label: "Settings", icon: "settings" },
  { id: "analytics", label: "Analytics", icon: "chart" },
  { id: "logs", label: "Logs", icon: "terminal" },
];

function tabFromPath(owner: boolean): PortalTab {
  const tab = developerTabFromPath();
  if ((tab === "access" || tab === "review") && !owner) return "overview";
  return tab;
}

function when(timestamp: number | null | undefined) {
  if (!timestamp) return "Never";
  return new Date(timestamp * 1000).toLocaleString();
}

export function DeveloperPortalPage() {
  const { t } = useStrings("dashboard");
  const [auth, setAuth] = useState<AuthStatus | null>(null);
  const [me, setMe] = useState<DeveloperMe | null>(null);
  // The developer portal renders its own shell, so it has to supply the staff
  // role the sidebar uses to show the staff workspace and mailbox entries.
  const [staffRole, setStaffRole] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [tab, setTab] = useState<PortalTab>(() => tabFromPath(false));
  // The address, kept in state so the portal re-renders on Back and Forward and
  // on a navigation into or out of one application's own workspace.
  const [routePath, setRoutePath] = useState<string>(() => currentPath());
  const [policyAgreed, setPolicyAgreed] = useState(false);
  const [policyDismissed, setPolicyDismissed] = useState(false);
  const [acceptingPolicy, setAcceptingPolicy] = useState(false);
  const [keys, setKeys] = useState<DeveloperKey[]>([]);
  const [logs, setLogs] = useState<DeveloperUsageEntry[]>([]);
  const [accessData, setAccessData] = useState<DeveloperAccessList | null>(null);
  const [loadingPanel, setLoadingPanel] = useState(false);
  const [allLogs, setAllLogs] = useState(false);
  // Analytics has its own window and its own owner-wide switch: the overview
  // should not change the logs tab's filter when either one moves.
  const [windowDays, setWindowDays] = useState<number>(14);
  const [allDevelopers, setAllDevelopers] = useState(false);
  const [keyApplications, setKeyApplications] = useState<DeveloperApplication[]>([]);
  // The create and edit forms live in a popup, so the page only records which
  // key (if any) the popup is working on.
  const [keyDialog, setKeyDialog] = useState<{ mode: "create" } | { mode: "edit"; key: DeveloperKey } | null>(null);
  const [keySecret, setKeySecret] = useState<{ title: string; name: string; secret: string } | null>(null);
  const [savingKey, setSavingKey] = useState(false);
  const [confirmRevokeKey, setConfirmRevokeKey] = useState("");
  const [confirmRotateKey, setConfirmRotateKey] = useState("");
  const [confirmDeleteKey, setConfirmDeleteKey] = useState("");
  const [accessUserId, setAccessUserId] = useState("");
  const [accessNotes, setAccessNotes] = useState("");
  const [accessScopes, setAccessScopes] = useState<string[]>([]);
  const [accessEnabled, setAccessEnabled] = useState(true);
  const [savingAccess, setSavingAccess] = useState(false);
  const [confirmRevokeAccess, setConfirmRevokeAccess] = useState("");
  const [accessQuery, setAccessQuery] = useState("");
  const [appealNotes, setAppealNotes] = useState<Record<string, string>>({});
  const [reviewingAppeal, setReviewingAppeal] = useState("");

  // Beta popups stay mounted for their closing animation; non-beta closes at once.
  const keyDialogPopup = useBetaPopupValue(keyDialog);
  const keySecretPopup = useBetaPopupValue(keySecret);
  const policyPopup = useBetaPopup(Boolean(me?.access.enabled && !me.access.policy_accepted && !policyDismissed));

  const isOwner = Boolean(me?.access.is_owner);
  const applicationRoute = developerApplicationRoute(routePath);
  const applicationId = applicationRoute.id;
  const tabs = useMemo(
    () => applicationId
      ? APPLICATION_TABS
      : isOwner ? [...PORTAL_TABS, OWNER_REVIEW_TAB, OWNER_ACCESS_TAB] : PORTAL_TABS,
    [applicationId, isOwner],
  );

  useEffect(() => {
    let active = true;
    getAuth()
      .then(async (authStatus) => {
        if (!active) return;
        setAuth(authStatus);
        if (!authStatus.authenticated) return;
        const [developer, staffStatus] = await Promise.all([
          getDeveloperMe(),
          getStaffMe().catch(() => null),
        ]);
        if (!active) return;
        setMe(developer);
        setStaffRole(staffStatus?.role || null);
        setTab(tabFromPath(developer.access.is_owner));
      })
      .catch((reason) => {
        if (active) setError(reason instanceof Error ? reason.message : "The developer portal is unavailable.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => { active = false; };
  }, []);

  // The active tab is the address, so Back and Forward move between tabs the
  // same way they move between pages.
  useEffect(() => {
    const sync = () => {
      setRoutePath(currentPath());
      setTab(tabFromPath(Boolean(me?.access.is_owner)));
    };
    window.addEventListener("popstate", sync);
    return () => window.removeEventListener("popstate", sync);
  }, [me?.access.is_owner]);

  useEffect(() => {
    // An application's own pages keep their id in the path; the portal's tab
    // normalisation must not collapse them back to the applications list.
    if (applicationId) return;
    if (!me?.access.enabled) return;
    if (!tabs.some((item) => item.id === tab)) {
      // An owner-only address in a session that is not the owner: show the
      // overview and put the address back where it can stay.
      setTab("overview");
      window.history.replaceState(null, "", publicPath(developerPortalPath("overview")));
      return;
    }
    const target = developerPortalPath(tab);
    if (window.location.pathname !== publicPath(target)) {
      window.history.replaceState(null, "", publicPath(target));
    }
  }, [applicationId, me?.access.enabled, tab, tabs]);

  const loadKeys = useCallback(async () => {
    setLoadingPanel(true);
    try {
      const [result, applications] = await Promise.all([
        getDeveloperKeys(),
        getDeveloperApplications(),
      ]);
      setKeys(result.keys);
      setKeyApplications(applications.applications.filter((application) => application.status === "approved"));
    } catch (reason) {
      notifyError(reason instanceof Error ? reason.message : "API keys could not be loaded.", "developer-keys");
    } finally {
      setLoadingPanel(false);
    }
  }, []);

  const loadLogs = useCallback(async () => {
    setLoadingPanel(true);
    try {
      const result = await getDeveloperLogs(allLogs);
      setLogs(result.entries);
    } catch (reason) {
      notifyError(reason instanceof Error ? reason.message : "Usage logs could not be loaded.", "developer-logs");
    } finally {
      setLoadingPanel(false);
    }
  }, [allLogs]);

  const loadAccess = useCallback(async () => {
    if (!isOwner) return;
    setLoadingPanel(true);
    try {
      setAccessData(await getDeveloperAccess());
    } catch (reason) {
      notifyError(reason instanceof Error ? reason.message : "Developer access could not be loaded.", "developer-access");
    } finally {
      setLoadingPanel(false);
    }
  }, [isOwner]);

  useEffect(() => {
    if (!me?.access.enabled) return;
    if (tab === "keys") void loadKeys();
    if (tab === "logs") void loadLogs();
    if (tab === "access") void loadAccess();
  }, [tab, me?.access.enabled, loadKeys, loadLogs, loadAccess]);

  // The overview is the only tab that shows analytics, so the poll only runs
  // while it is open. Owners can widen the figures to every developer.
  const analytics = useLiveResource(
    `developer-analytics:${windowDays}:${allDevelopers ? "all" : "self"}`,
    () => getDeveloperAnalytics(windowDays, allDevelopers),
    {
      enabled: Boolean(me?.access.enabled) && !applicationId && tab === "overview",
      intervalMs: 30_000,
      fallbackError: "Analytics could not be loaded.",
    },
  );

  const changeTab = (next: string) => {
    // The path is the tab: pushing it is what the shell's own popstate listener
    // reads back, and it keeps the address shareable and reloadable.
    // Inside an application the shell only offers that application's pages.
    if (applicationId) {
      navigate(developerApplicationPath(applicationId, next as DeveloperApplicationPage));
      return;
    }
    navigate(developerPortalPath(next as PortalTab));
  };

  const acceptPolicy = async () => {
    if (!policyAgreed || !auth?.csrf_token || acceptingPolicy) return;
    setAcceptingPolicy(true);
    try {
      const result = await acceptDeveloperPolicy(auth.csrf_token);
      setMe((current) => current ? { ...current, access: result.access } : current);
      setPolicyDismissed(true);
      notifySuccess("Developer guidelines accepted.", "developer-policy");
    } catch (reason) {
      notifyError(reason instanceof Error ? reason.message : "The guidelines could not be saved.", "developer-policy");
    } finally {
      setAcceptingPolicy(false);
    }
  };

  // The permissions a key may carry for one application: the application's
  // approved scopes inside the developer's own grant. A generic key leaves out
  // the restricted scopes and the warn pair, which need a reviewed application.
  const scopesForApplication = (applicationId: string): DeveloperScope[] => {
    if (!me) return [];
    const application = keyApplications.find((item) => item.id === applicationId);
    return application
      ? me.scopes.filter((scope) => me.access.scopes.includes(scope.key) && application.approved_scopes.includes(scope.key))
      : me.scopes.filter((scope) => me.access.scopes.includes(scope.key) && !scope.restricted && !scope.key.startsWith("warns:"));
  };

  const saveKey = async (values: DeveloperKeyFormValues) => {
    if (!auth?.csrf_token || savingKey) return;
    const dialog = keyDialog;
    setSavingKey(true);
    try {
      if (dialog?.mode === "edit") {
        const result = await updateDeveloperKey(dialog.key.id, values.name, values.scopes, auth.csrf_token);
        setKeys((current) => current.map((key) => key.id === result.key.id ? result.key : key));
        notifySuccess("API key updated.", "developer-key");
      } else {
        const result = await createDeveloperKey(values.name, values.scopes, auth.csrf_token, values.applicationId || undefined);
        setKeys((current) => [result.key, ...current]);
        setMe((current) => current ? { ...current, key_count: current.key_count + 1 } : current);
        setKeySecret({ title: "Your new API key", name: result.key.name, secret: result.secret });
        notifySuccess("API key created. Copy it now; it will not be shown again.", "developer-key");
      }
      setKeyDialog(null);
    } catch (reason) {
      notifyError(reason instanceof Error ? reason.message : "The API key could not be saved.", "developer-key");
    } finally {
      setSavingKey(false);
    }
  };

  const revokeKey = async (keyId: string) => {
    if (!auth?.csrf_token) return;
    try {
      await revokeDeveloperKey(keyId, auth.csrf_token);
      setKeys((current) => current.map((key) => key.id === keyId ? { ...key, revoked_at: Date.now() / 1000 } : key));
      setMe((current) => current ? { ...current, key_count: Math.max(0, current.key_count - 1) } : current);
      setConfirmRevokeKey("");
      notifySuccess("API key revoked.", "developer-key");
    } catch (reason) {
      notifyError(reason instanceof Error ? reason.message : "The key could not be revoked.", "developer-key");
    }
  };

  // A rotation keeps the key's name, permissions and binding and only replaces
  // the secret, so the card stays where it is and the old secret stops working.
  const rotateKey = async (keyId: string) => {
    if (!auth?.csrf_token) return;
    const key = keys.find((item) => item.id === keyId);
    try {
      const result = await rotateDeveloperKey(keyId, auth.csrf_token);
      setKeys((current) => current.map((item) => item.id === result.key.id ? result.key : item));
      setConfirmRotateKey("");
      setKeySecret({ title: "Your rotated API key", name: result.key.name, secret: result.secret });
      notifySuccess("API key rotated. The old secret no longer works.", "developer-key");
    } catch (reason) {
      notifyError(reason instanceof Error ? reason.message : `The key ${key ? `for ${key.name} ` : ""}could not be rotated.`, "developer-key");
    }
  };

  const removeKey = async (keyId: string) => {
    if (!auth?.csrf_token) return;
    try {
      await deleteDeveloperKey(keyId, auth.csrf_token);
      setKeys((current) => current.filter((key) => key.id !== keyId));
      setConfirmDeleteKey("");
      notifySuccess("Revoked key deleted.", "developer-key");
    } catch (reason) {
      notifyError(reason instanceof Error ? reason.message : "The key could not be deleted.", "developer-key");
    }
  };

  const editAccess = (row: DeveloperAccessList["developers"][number]) => {
    setAccessUserId(row.user_id);
    setAccessNotes(row.notes || "");
    setAccessScopes(row.scopes);
    setAccessEnabled(row.enabled);
    setConfirmRevokeAccess("");
  };

  const saveAccess = async () => {
    if (!auth?.csrf_token || savingAccess) return;
    if (!/^\d{1,22}$/.test(accessUserId.trim())) {
      notifyError("Enter a valid Discord user ID.", "developer-access");
      return;
    }
    setSavingAccess(true);
    try {
      await grantDeveloperAccess(accessUserId.trim(), {
        scopes: accessScopes,
        enabled: accessEnabled,
        notes: accessNotes,
      }, auth.csrf_token);
      notifySuccess("Developer access saved.", "developer-access");
      setAccessUserId("");
      setAccessNotes("");
      setAccessScopes([]);
      setAccessEnabled(true);
      await loadAccess();
    } catch (reason) {
      notifyError(reason instanceof Error ? reason.message : "Developer access could not be saved.", "developer-access");
    } finally {
      setSavingAccess(false);
    }
  };

  const removeAccess = async (userId: string) => {
    if (!auth?.csrf_token) return;
    try {
      setConfirmRevokeAccess("");
      await revokeDeveloperAccess(userId, auth.csrf_token);
      setAccessUserId("");
      notifySuccess("Developer access revoked.", "developer-access");
      await loadAccess();
    } catch (reason) {
      notifyError(reason instanceof Error ? reason.message : "Access could not be revoked.", "developer-access");
    }
  };

  const reviewAppeal = async (appeal: DeveloperAppeal, status: "approved" | "denied") => {
    if (!auth?.csrf_token || reviewingAppeal) return;
    setReviewingAppeal(appeal.id);
    try {
      await reviewDeveloperAppeal(appeal.id, status, appealNotes[appeal.id] || "", auth.csrf_token);
      notifySuccess(
        status === "approved" ? "Appeal approved; access restored." : "Appeal denied; suspension remains.",
        "developer-appeals",
      );
      setAppealNotes((current) => ({ ...current, [appeal.id]: "" }));
      await loadAccess();
    } catch (reason) {
      notifyError(reason instanceof Error ? reason.message : "The appeal decision could not be saved.", "developer-appeals");
    } finally {
      setReviewingAppeal("");
    }
  };

  const shell = (content: React.ReactNode, activeTab: PortalTab = tab) => (
    <DashboardShell
      user={auth!.user!}
      guilds={[]}
      selectedGuild={null}
      view="overview"
      section="overview"
      userTab="overview"
      stats={null}
      onHome={() => navigate(dashboardUserPath("overview"))}
      onServers={() => navigate(dashboardServersPath())}
      onGuildChange={() => navigate(dashboardUserPath("overview"))}
      onSectionChange={() => navigate(dashboardUserPath("overview"))}
      onUserTabChange={() => navigate(dashboardUserPath("overview"))}
      onRefresh={() => window.location.reload()}
      refreshing={false}
      staffRole={staffRole}
      developerAccess
      developerTabs={tabs}
      activeDeveloperTab={applicationId ? applicationRoute.page : activeTab}
      onDeveloperTabChange={changeTab}
    >
      {content}
    </DashboardShell>
  );

  if (loading) return <div className="dashboard-state"><div className="loading-ring" /><p>Opening the developer portal…</p></div>;
  if (!auth) return <div className="dashboard-state"><div className="loading-ring" /><p>{t("auth.connecting")}</p></div>;
  if (!auth.authenticated) {
    return <AuthScreen
      eyebrow="Developer portal"
      title={<>Build with <em>Niko.</em></>}
      description="Sign in with Discord to open your developer workspace."
      back={{ label: t("auth.back"), onClick: () => navigate("/") }}
    >
      {/* Signing in returns to the tab the address named, not the overview. */}
      <DiscordSignIn next={currentPath()} available={auth.oauth_available} />
    </AuthScreen>;
  }
  if (error) {
    return <AuthScreen
      mark="!"
      eyebrow="Developer portal"
      title={<>Portal <em>unavailable.</em></>}
      description={error}
      back={{ label: t("auth.back"), onClick: () => navigate("/dashboard") }}
    >
      <button className="button button-primary full-width" onClick={() => window.location.reload()}>Try again</button>
    </AuthScreen>;
  }
  if (me?.access.suspended) {
    const suspension = me.suspension || me.access.suspension;
    const appeal = me.appeal || me.access.appeal;
    return shell(
      <DeveloperPage
        eyebrow="Developer API · access limited"
        title="API access is suspended."
        text="Automated abuse protection paused this account. All API keys belonging to it have been revoked, and key management is locked until an appeal is approved."
        actions={<>
          <a className="button button-primary" href="/discord">Open a support ticket <Icon name="arrow" /></a>
          <a className="button button-muted" href={siteHref("/developers/rate-limits")}>Read the rate-limit guide</a>
          <a className="button button-muted" href={siteHref("/developers/policies")}>Developer policies</a>
        </>}
      >
        <section className="dash-panel settings-panel">
          <SectionTitle label="Account status" title="Access paused" detail="The facts behind this restriction and the current appeal state." icon="shield" />
          <div className="developer-suspension-facts">
            <div><span>Reason</span><strong>{suspension?.reason || "Automated abuse detection"}</strong></div>
            <div><span>Suspended</span><strong>{when(suspension?.at)}</strong></div>
            <div><span>Appeal</span><strong>{appeal ? appeal.status[0].toUpperCase() + appeal.status.slice(1) : "Not submitted"}</strong></div>
          </div>
          {appeal?.status === "pending" ? (
            <p className="setting-note" role="status"><strong>Your appeal is under review.</strong> Staff will send the decision in the same Discord DM that carried the appeal button. Keep that DM available.</p>
          ) : appeal?.status === "denied" ? (
            <p className="setting-note" role="status"><strong>Your appeal was denied.</strong> {appeal.note || "The decision was sent to your DMs. Open a support ticket if you need clarification."}</p>
          ) : (
            <p className="setting-note" role="status"><strong>Appeal from your DMs.</strong> Niko sent this account a DM with a persistent <strong>Submit an appeal</strong> button. If you cannot find it, open a support ticket.</p>
          )}
        </section>
      </DeveloperPage>,
    );
  }
  if (!me?.access.enabled) {
    return <AuthScreen
      eyebrow="Developer access"
      title={<>Access is <em>invite-only.</em></>}
      description="Developer API access is granted through a support ticket. Join the Niko support server and open a ticket to tell us what you are building."
      back={{ label: "Return to dashboard", onClick: () => navigate(dashboardUserPath("overview")) }}
    >
      <div className="developer-access-actions">
        <a className="button button-primary full-width" href="/discord">Join the support server <Icon name="arrow" /></a>
        <a className="button button-muted full-width" href={siteHref("/developers")}>Read the developer docs</a>
      </div>
    </AuthScreen>;
  }

  const policyModal = policyPopup.visible ? (
    <div className={`developer-policy-backdrop${policyPopup.closing ? " is-closing" : ""}`}>
      <section className={`developer-policy-modal${policyPopup.closing ? " is-closing" : ""}`} role="dialog" aria-modal="true" aria-labelledby="developer-policy-title">
        <span className="beta-popup-media" aria-hidden="true"><Icon name="file" size={22} /></span>
        <span className="developer-policy-kicker">Before your first key</span>
        <h2 id="developer-policy-title">Read the developer guidelines</h2>
        <p>API access is a responsibility. The full developer policies live in the developer documentation, beside the endpoint reference.</p>
        <ul>
          <li>Only request the scopes your integration actually needs.</li>
          <li>Never expose API keys, user IDs, or blacklist data in client-side code or public logs.</li>
          <li>Respect Discord's terms, server privacy choices, and user data-removal requests.</li>
          <li>Do not scrape, resell, or redistribute Niko data outside the approved integration.</li>
          <li>Report a leaked key or unexpected data exposure through the support server immediately.</li>
        </ul>
        <a className="developer-policy-link" href={siteHref("/developers/policies")} target="_blank" rel="noreferrer">Read the full developer policies <Icon name="external" size={14} /></a>
        <label className="developer-policy-agree">
          <input type="checkbox" checked={policyAgreed} onChange={(event) => setPolicyAgreed(event.target.checked)} />
          <span>I have read and agree to follow the developer policies and guidelines.</span>
        </label>
        <div className="developer-policy-actions">
          <button className="button button-primary" onClick={acceptPolicy} disabled={!policyAgreed || acceptingPolicy}>
            {acceptingPolicy ? "Saving…" : "Agree and continue"}
          </button>
          <button className="button button-muted" onClick={() => setPolicyDismissed(true)}>Review later</button>
        </div>
      </section>
    </div>
  ) : null;

  const totals = analytics.data?.totals;
  const peakHour = analytics.data?.peak.hour ?? null;
  const grantedScopes = me.scopes.filter((scope) => me.access.scopes.includes(scope.key));
  const changeNote = totals && totals.change_percent !== null
    ? `${totals.change_percent > 0 ? "+" : ""}${totals.change_percent}% vs the ${windowDays} days before`
    : "No earlier window to compare";

  const overview = (
    <DeveloperPage
      eyebrow="Developer portal"
      title="Build with Niko."
      text="Your keys, the traffic they carry, and the permissions behind them. Every figure covers the window you pick and comes from the portal's own request log."
      actions={<>
        <button className="button button-primary" onClick={() => changeTab("applications")}>Register a bot application <Icon name="arrow" /></button>
        <a className="button button-muted" href={siteHref("/developers")}>Developer documentation <Icon name="external" /></a>
      </>}
    >
      <div className="dash-stats developer-overview-stats">
        <StatCard label={`Requests · ${windowDays} days`} value={formatNumber(totals?.requests ?? 0)} note={changeNote} />
        <StatCard label="Success rate" value={`${totals?.success_rate ?? 0}%`} note={`${formatNumber(totals?.errors ?? 0)} errors recorded`} />
        <StatCard label="Average latency" value={`${totals?.average_ms ?? 0} ms`} note={`95th percentile ${totals?.p95_ms ?? 0} ms`} />
        <StatCard
          label="Peak hour"
          value={peakHour === null ? "—" : `${String(peakHour).padStart(2, "0")}:00`}
          note={peakHour === null ? "No traffic yet" : `${formatNumber(analytics.data?.peak.hour_requests ?? 0)} requests then · UTC`}
        />
      </div>

      {analytics.stale ? (
        <div className="notice warning" role="status">These figures are the last ones that loaded. The portal is retrying in the background.</div>
      ) : null}

      <section className="dash-panel settings-panel">
        <SectionTitle label="Account" title="Access at a glance" detail="The grant, the agreement, and the keys that carry your calls." icon="shield" />
        <div className="developer-overview-facts">
          <div><span>Access</span><strong>Approved</strong><small>{me.access.is_owner ? "Bot owner · full scope" : "Granted by the Niko owner"}</small></div>
          <div><span>Policy</span><strong>{me.access.policy_accepted ? "Accepted" : "Action needed"}</strong><small>Version {me.policy_version} · {me.policy_updated}</small></div>
          <div><span>Active keys</span><strong>{me.key_count}</strong><small>Secrets are shown once</small></div>
          <div><span>Last request</span><strong>{when(totals?.last_request_at)}</strong><small>{totals?.endpoints ? `${totals.endpoints} endpoint${totals.endpoints === 1 ? "" : "s"} used` : "No calls in this window"}</small></div>
        </div>
        {!me.access.policy_accepted ? (
          <div className="notice warning" role="status">
            <strong>Accept the guidelines to create keys.</strong>{" "}
            <button className="developer-inline-button" onClick={() => setPolicyDismissed(false)}>Open the agreement</button>
          </div>
        ) : null}
      </section>

      <DeveloperUsageAnalytics
        data={analytics.data}
        loading={analytics.loading}
        error={analytics.error}
        windowDays={windowDays}
        onWindowChange={setWindowDays}
        isOwner={me.access.is_owner}
        allDevelopers={allDevelopers}
        onAllDevelopersChange={setAllDevelopers}
        onRefresh={analytics.refresh}
        refreshing={analytics.loading}
      />

      <div className="developer-usage-columns">
        <section className="dash-panel settings-panel developer-quickstart">
          <SectionTitle label="Quick start" title="Your first request" detail="Send the key as a bearer token against the website API base URL." icon="terminal" />
          <p>Send the key as a bearer token. The base URL is <code>/api/v1</code> on the website; an API subdomain omits the <code>/api</code> prefix.</p>
          <pre><code>{`curl https://nikobot.cc/api/v1/economy/leaderboard \
  -H "Authorization: Bearer niko_dev_..."`}</code></pre>
        </section>

        <section className="dash-panel settings-panel">
          <SectionTitle label="Your permissions" title="Granted scopes" detail="Every permission this developer account can use across its keys and applications." icon="lock" />
          {grantedScopes.length === 0 ? (
            <div className="empty-state">No scopes have been granted yet.</div>
          ) : (
            <div className="developer-overview-scopes">
              {grantedScopes.map((scope) => (
                <span key={scope.key} title={scope.description}>
                  <code>{scope.key}</code>
                  <small>{scope.label}</small>
                </span>
              ))}
            </div>
          )}
        </section>
      </div>
    </DeveloperPage>
  );

  const keysPanel = (
    <DeveloperPage
      eyebrow="Credentials"
      title="API keys"
      text="Each key carries a subset of your approved permissions. Bind it to an approved application for warn sync and webhook delivery."
      actions={<>
        <button
          className="button button-primary"
          onClick={() => (me.access.policy_accepted ? setKeyDialog({ mode: "create" }) : setPolicyDismissed(false))}
        >
          Create API key <Icon name="plus" />
        </button>
        <a className="button button-muted" href={siteHref("/developers/authentication")}>Key safety <Icon name="external" /></a>
      </>}
    >
      {!me.access.policy_accepted && (
        <div className="notice warning" role="status">
          <strong>Accept the guidelines first.</strong> Key creation is locked until you agree to the developer policies.{" "}
          <button className="developer-inline-button" onClick={() => setPolicyDismissed(false)}>Open the agreement</button>
        </div>
      )}

      <section className="dash-panel settings-panel">
        <SectionTitle
          label="Your keys"
          title={`${keys.filter((key) => !key.revoked_at).length} active`}
          detail="Every key you hold. The menu on a key can edit it, rotate its secret, revoke it, or delete it once it is revoked."
          icon="lock"
          action={<button className="button button-muted button-small" onClick={loadKeys} disabled={loadingPanel}><Icon name="refresh" /> Refresh</button>}
        />
        {loadingPanel && keys.length === 0 ? <div className="empty-state">Loading keys…</div> : keys.length === 0 ? <div className="empty-state">No API keys yet.</div> : (
          <div className="developer-key-list">
            {keys.map((key) => (
              <article key={key.id} className={`developer-key-row${key.revoked_at ? " is-revoked" : ""}`}>
                <div className="developer-key-main">
                  <div><strong>{key.name}</strong><code>{key.prefix}…</code></div>
                  <div className="developer-key-meta"><span>Created {when(key.created_at)}</span><span>Last used {when(key.last_used_at)}</span>{key.application_id ? <span>App {keyApplications.find((application) => application.id === key.application_id)?.name || key.application_id}</span> : <span>Generic key</span>}{key.revoked_at ? <span className="developer-key-revoked">Revoked</span> : null}</div>
                  <div className="developer-key-scopes">{key.scopes.map((scope) => <code key={scope}>{scope}</code>)}</div>
                </div>
                <DeveloperKeyMenu
                  label={key.name}
                  items={key.revoked_at
                    ? [
                      { id: "delete", label: "Delete key", icon: "trash", danger: true, onSelect: () => setConfirmDeleteKey(key.id) },
                    ]
                    : [
                      { id: "edit", label: "Edit key", icon: "edit", onSelect: () => setKeyDialog({ mode: "edit", key }) },
                      { id: "rotate", label: "Rotate secret", icon: "rotate", onSelect: () => setConfirmRotateKey(key.id) },
                      { id: "revoke", label: "Revoke key", icon: "close", danger: true, onSelect: () => setConfirmRevokeKey(key.id) },
                    ]}
                />
              </article>
            ))}
          </div>
        )}
      </section>
    </DeveloperPage>
  );

  const logsPanel = (
    <DeveloperPage
      eyebrow="Observability"
      title="API usage logs"
      text="Every keyed request is recorded with its scope, response status, and latency. Secrets and query strings are never logged."
      actions={<button className="button button-muted button-small" onClick={loadLogs} disabled={loadingPanel}><Icon name="refresh" /> Refresh</button>}
    >
      <section className="dash-panel settings-panel">
        <SectionTitle label="Request history" title="Recent API activity" detail="A live record of authenticated requests, newest first." icon="chart" />
        {me.access.is_owner && (
          <SettingCards className="developer-log-filter">
            <SettingCard title="All developers" hint="Include requests from every developer account, not just yours." action={<Switch checked={allLogs} onCheckedChange={setAllLogs} aria-label="Show all developer requests" />} />
          </SettingCards>
        )}
        {loadingPanel && logs.length === 0 ? <div className="empty-state">Loading usage…</div> : logs.length === 0 ? <div className="empty-state">No API requests have been logged yet.</div> : (
          <div className="developer-table-wrap">
            <table className="developer-table">
              <thead><tr><th>Time</th><th>Key</th><th>Request</th><th>Scope</th><th>Status</th><th>Latency</th>{allLogs ? <th>Developer</th> : null}</tr></thead>
              <tbody>{logs.map((entry) => (
                <tr key={entry.id}>
                  <td data-label="Time">{when(entry.at)}</td>
                  <td data-label="Key"><strong>{entry.key_name}</strong><code>{entry.key_prefix}…</code></td>
                  <td data-label="Request"><code>{entry.method} {entry.path.replace(/^\/api/, "")}</code></td>
                  <td data-label="Scope"><code>{entry.scope || "—"}</code></td>
                  <td data-label="Status"><span className={`developer-status${entry.status >= 400 ? " is-error" : ""}`}>{entry.status}</span></td>
                  <td data-label="Latency">{entry.latency_ms} ms</td>
                  {allLogs ? <td data-label="Developer"><code>{entry.user_id}</code></td> : null}
                </tr>
              ))}</tbody>
            </table>
          </div>
        )}
      </section>
    </DeveloperPage>
  );

  const filteredDevelopers = (accessData?.developers || []).filter((row) => {
    const query = accessQuery.trim().toLowerCase();
    if (!query) return true;
    return `${row.user_id} ${row.username} ${row.display_name} ${row.notes}`.toLowerCase().includes(query);
  });
  const appeals = accessData?.appeals || [];
  const pendingAppeals = appeals.filter((appeal) => appeal.status === "pending");
  const appealDeveloper = (userId?: string) => accessData?.developers.find((row) => row.user_id === userId);
  const owners = accessData?.owners || [];
  const revokeTarget = accessData?.developers.find((row) => row.user_id === confirmRevokeAccess) || null;
  const rosterEmpty = owners.length + filteredDevelopers.length === 0;

  const accessPanel = (
    <DeveloperPage
      eyebrow="Owner only"
      title="Access management"
      text="Grant a developer access, choose the scopes they may use, and revoke everything in one place."
      actions={<button className="button button-muted button-small" onClick={loadAccess} disabled={loadingPanel}><Icon name="refresh" /> Refresh</button>}
    >
      <section className="dash-panel settings-panel">
        <SectionTitle label="Grant or edit" title="Developer access" detail="Enter a Discord user ID, set their permissions, and choose whether the account is active." icon="users" />
        <div className="form-grid">
          <Field label="Discord user ID" hint="The account must be reachable by Niko before it can use a key."><input value={accessUserId} inputMode="numeric" placeholder="1052690741874401360" onChange={(event) => setAccessUserId(event.target.value.replace(/\D/g, ""))} /></Field>
          <Field label="Internal note" hint="Visible only to owners in this roster."><input value={accessNotes} maxLength={1000} placeholder="What are they building?" onChange={(event) => setAccessNotes(event.target.value)} /></Field>
          <div className="developer-field-wide">
            <Field label="Approved permissions" hint="These permissions are available to every key this developer creates.">
              <DeveloperScopePicker scopes={accessData?.scopes || me.scopes} selected={accessScopes} onToggle={(scope) => setAccessScopes((current) => current.includes(scope) ? current.filter((item) => item !== scope) : [...current, scope])} />
            </Field>
          </div>
        </div>
        <SettingCards>
          <SettingCard title="Access enabled" hint="Disabled developers keep their history but cannot authenticate with a key." action={<Switch checked={accessEnabled} onCheckedChange={setAccessEnabled} aria-label="Developer access enabled" />} />
        </SettingCards>
        <div className="setting-footer">
          <span role="status">Saving replaces the permissions and status for this developer.</span>
          <button className="button button-primary" onClick={saveAccess} disabled={savingAccess || !accessUserId.trim()}>{savingAccess ? "Saving…" : accessUserId && accessData?.developers.some((row) => row.user_id === accessUserId) ? "Save changes" : "Grant access"}</button>
        </div>
      </section>

      <section className="dash-panel settings-panel">
        <SectionTitle label="Owner review" title="Suspension appeals" detail="Review the developer's explanation before restoring or denying API access." icon="shield" action={<span className="developer-status">{pendingAppeals.length} pending</span>} />
        {appeals.length === 0 ? <div className="empty-state">No suspension appeals have been submitted.</div> : (
          <div className="developer-appeal-list">
            {appeals.map((appeal) => {
              const developer = appealDeveloper(appeal.user_id);
              const name = developer?.display_name || developer?.username || appeal.user_id || "Developer";
              return (
                <article key={appeal.id} className={`developer-appeal-card is-${appeal.status}`}>
                  <div className="developer-appeal-head">
                    <div><strong>{name}</strong><small>{appeal.user_id} · {when(appeal.created_at)}</small></div>
                    <span className={`developer-status${appeal.status === "denied" ? " is-off" : ""}`}>{appeal.status}</span>
                  </div>
                  <p>{appeal.text}</p>
                  {appeal.note ? <div className="developer-appeal-note"><span>Staff note</span>{appeal.note}</div> : null}
                  {appeal.status === "pending" ? (
                    <div className="developer-appeal-review">
                      <Field label="Decision note" hint="Optional note included in the decision DM.">
                        <textarea
                          value={appealNotes[appeal.id] || ""}
                          maxLength={2000}
                          placeholder="Optional note included in the decision DM"
                          onChange={(event) => setAppealNotes((current) => ({ ...current, [appeal.id]: event.target.value }))}
                        />
                      </Field>
                      <div className="developer-appeal-actions">
                        <button className="button button-primary button-small" onClick={() => reviewAppeal(appeal, "approved")} disabled={Boolean(reviewingAppeal)}>Approve and restore</button>
                        <button className="button button-small developer-danger" onClick={() => reviewAppeal(appeal, "denied")} disabled={Boolean(reviewingAppeal)}>Deny appeal</button>
                      </div>
                    </div>
                  ) : null}
                </article>
              );
            })}
          </div>
        )}
      </section>

      <section className="dash-panel settings-panel">
        <SectionTitle label="Approved developers" title={`${accessData?.developers.filter((row) => row.enabled).length || 0} active`} detail="Everyone who can currently authenticate with the Developer API." icon="users" />
        <div className="developer-search-field">
          <Field label="Search developers" hint="Filter the roster by name, ID, or note.">
            <input type="search" value={accessQuery} placeholder="Search by name, ID, or note" onChange={(event) => setAccessQuery(event.target.value)} />
          </Field>
        </div>
        {loadingPanel && !accessData ? (
          <div className="empty-state">Loading access roster…</div>
        ) : rosterEmpty ? (
          <div className="empty-state">{accessData?.developers.length ? "No developer matches that search." : "No developers have been granted access yet."}</div>
        ) : (
          <SettingCards stacked>
            {owners.map((owner) => (
              <SettingCard
                key={owner.user_id}
                className="developer-roster-card is-owner"
                title="Bot owner"
                hint={
                  <span className="developer-roster-hint">
                    <span className="developer-roster-meta">{owner.user_id}{owner.notes ? ` · ${owner.notes}` : ""}</span>
                    <span className="developer-key-scopes">{owner.scopes.map((scope) => <code key={scope}>{scope}</code>)}</span>
                  </span>
                }
                action={<span className="developer-status">Owner</span>}
              />
            ))}
            {filteredDevelopers.map((row) => {
              const name = row.display_name || row.username || row.user_id;
              return (
                <SettingCard
                  key={row.user_id}
                  className={`developer-roster-card${row.enabled ? "" : " is-disabled"}`}
                  title={
                    <span className="developer-roster-title">
                      <MemberAvatar name={name} avatarUrl={row.avatar_url} className="developer-roster-avatar" />
                      <span>{name}</span>
                    </span>
                  }
                  hint={
                    <span className="developer-roster-hint">
                      <span className="developer-roster-meta">{row.user_id} · {row.key_count} key{row.key_count === 1 ? "" : "s"} · Last used {when(row.last_used_at)}</span>
                      {row.notes ? <span className="developer-roster-note">{row.notes}</span> : null}
                      <span className="developer-key-scopes">{row.scopes.map((scope) => <code key={scope}>{scope}</code>)}</span>
                    </span>
                  }
                  action={<>
                    <span className={`developer-status${row.enabled ? "" : " is-off"}`}>{row.enabled ? "Active" : "Disabled"}</span>
                    <button className="button button-small button-muted" onClick={() => editAccess(row)}>Edit</button>
                    <button className="button button-small developer-danger" onClick={() => setConfirmRevokeAccess(row.user_id)}>Revoke</button>
                  </>}
                />
              );
            })}
          </SettingCards>
        )}
      </section>

      <ConfirmDialog
        open={Boolean(confirmRevokeAccess)}
        title="Revoke developer access"
        body={`${revokeTarget ? revokeTarget.display_name || revokeTarget.username || revokeTarget.user_id : "This developer"} loses API access immediately, and every key they hold stops working.`}
        confirmLabel="Revoke access"
        cancelLabel="Cancel"
        danger
        onConfirm={() => removeAccess(confirmRevokeAccess)}
        onCancel={() => setConfirmRevokeAccess("")}
      />
    </DeveloperPage>
  );

  const content = applicationId
    ? <DeveloperApplicationView applicationId={applicationId} page={applicationRoute.page} auth={auth} me={me} />
    : tab === "applications"
      ? <DeveloperApplicationsView auth={auth} me={me} />
      : tab === "review"
      ? <DeveloperApplicationReviewView auth={auth} />
      : tab === "keys"
        ? keysPanel
        : tab === "logs"
          ? logsPanel
          : tab === "access"
            ? accessPanel
            : overview;
  const keyName = (keyId: string) => keys.find((key) => key.id === keyId)?.name || "this key";

  // Both key forms and the one-time secret are popups, so the page keeps the
  // cards in place behind them and only the popup changes.
  const shownKeyDialog = keyDialogPopup.value;
  const shownKeySecret = keySecretPopup.value;
  const keyDialogs = (
    <>
      {shownKeyDialog ? (
        <DeveloperKeyDialog
          mode={shownKeyDialog.mode}
          initialName={shownKeyDialog.mode === "edit" ? shownKeyDialog.key.name : ""}
          initialScopes={shownKeyDialog.mode === "edit" ? shownKeyDialog.key.scopes : []}
          initialApplicationId={shownKeyDialog.mode === "edit" ? shownKeyDialog.key.application_id || "" : ""}
          applications={keyApplications}
          scopesForApplication={scopesForApplication}
          busy={savingKey}
          closing={keyDialogPopup.closing}
          onSubmit={saveKey}
          onClose={() => setKeyDialog(null)}
        />
      ) : null}
      {shownKeySecret ? (
        <DeveloperSecretDialog
          title={shownKeySecret.title}
          name={shownKeySecret.name}
          secret={shownKeySecret.secret}
          closing={keySecretPopup.closing}
          onClose={() => setKeySecret(null)}
        />
      ) : null}
      <ConfirmDialog
        open={Boolean(confirmRevokeKey)}
        title="Revoke API key"
        body={`${keyName(confirmRevokeKey)} stops working immediately. Any service still sending it gets an error. The key stays in the list until you delete it.`}
        confirmLabel="Revoke key"
        cancelLabel="Cancel"
        danger
        onConfirm={() => revokeKey(confirmRevokeKey)}
        onCancel={() => setConfirmRevokeKey("")}
      />
      <ConfirmDialog
        open={Boolean(confirmRotateKey)}
        title="Rotate the secret"
        body={`The current secret for ${keyName(confirmRotateKey)} stops working immediately. A new secret is shown once, so update the service that holds it.`}
        confirmLabel="Rotate secret"
        cancelLabel="Cancel"
        onConfirm={() => rotateKey(confirmRotateKey)}
        onCancel={() => setConfirmRotateKey("")}
      />
      <ConfirmDialog
        open={Boolean(confirmDeleteKey)}
        title="Delete the key"
        body={`${keyName(confirmDeleteKey)} will be removed from the list for good. Its past requests stay in the usage log.`}
        confirmLabel="Delete key"
        cancelLabel="Cancel"
        danger
        onConfirm={() => removeKey(confirmDeleteKey)}
        onCancel={() => setConfirmDeleteKey("")}
      />
    </>
  );

  return <>{shell(content)}{policyModal}{keyDialogs}</>;
}
