import { useCallback, useEffect, useState } from "react";
import {
  createPartner,
  getAuth,
  getPartnerMe,
  getStaffMe,
  publishPartnerAd,
  savePartnerAd,
  updatePartner,
} from "../api";
import { AuthScreen, DiscordSignIn } from "../components/AuthScreen";
import { ConfirmDialog } from "../components/dashboard/ConfirmDialog";
import { DashboardShell } from "../components/dashboard/DashboardShell";
import { Field } from "../components/dashboard/FormField";
import { SectionTitle } from "../components/dashboard/SectionTitle";
import { SettingCard, SettingCards } from "../components/dashboard/SettingCards";
import { DeveloperPage } from "../components/developer/DeveloperLayout";
import { Icon } from "../components/Icon";
import { useStrings } from "../i18n";
import {
  currentPath,
  dashboardServersPath,
  dashboardUserPath,
  navigate,
  siteHref,
} from "../router";
import type { AuthStatus, PartnerMe, PartnerRecord } from "../types";

function PartnerAdCard({
  partner,
  csrfToken,
  manager,
  maxLength,
  onChanged,
}: {
  partner: PartnerRecord;
  csrfToken: string;
  manager: boolean;
  maxLength: number;
  onChanged: () => Promise<void>;
}) {
  const [message, setMessage] = useState(partner.ad_message || "");
  const [busy, setBusy] = useState("");
  const [feedback, setFeedback] = useState("");
  const [feedbackWarning, setFeedbackWarning] = useState(false);
  const [error, setError] = useState("");
  const [copied, setCopied] = useState(false);
  const [confirmRevoke, setConfirmRevoke] = useState(false);

  useEffect(() => {
    setMessage(partner.ad_message || "");
  }, [partner.ad_message]);

  const copyLink = async () => {
    setError("");
    try {
      await navigator.clipboard.writeText(partner.partner_url);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      setError("Copying failed — select the link manually.");
    }
  };

  const save = async () => {
    if (busy) return;
    setBusy("save");
    setError("");
    setFeedback("");
    setFeedbackWarning(false);
    try {
      const result = await savePartnerAd(partner.guild_id, message, csrfToken);
      setMessage(result.partner.ad_message || message);
      setFeedback(result.warning || (result.published ? "Ad saved and updated in the support server." : "Ad saved."));
      setFeedbackWarning(Boolean(result.warning));
      await onChanged();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "The ad could not be saved.");
    } finally {
      setBusy("");
    }
  };

  const republish = async () => {
    if (busy) return;
    setBusy("publish");
    setError("");
    setFeedback("");
    setFeedbackWarning(false);
    try {
      const result = await publishPartnerAd(partner.guild_id, csrfToken);
      setFeedback(result.warning || "Ad published in the support server.");
      setFeedbackWarning(Boolean(result.warning));
      await onChanged();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "The ad could not be published.");
    } finally {
      setBusy("");
    }
  };

  const setStatus = async (status: "active" | "revoked") => {
    if (busy) return;
    setBusy("status");
    setError("");
    setFeedback("");
    setFeedbackWarning(false);
    try {
      const result = await updatePartner(partner.guild_id, { status }, csrfToken);
      setConfirmRevoke(false);
      setFeedback(
        result.warning ||
          (status === "active" ? "Partnership restored." : "Partnership revoked and ad removed."),
      );
      setFeedbackWarning(Boolean(result.warning));
      await onChanged();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "The partnership could not be updated.");
    } finally {
      setBusy("");
    }
  };

  const hasLink = message.includes(partner.partner_url);
  const canSave = Boolean(message.trim()) && hasLink;

  return (
    <article className={`partner-portal-card${partner.active ? "" : " is-inactive"}`}>
      <header className="partner-portal-card-head">
        <div className="partner-portal-guild">
          {partner.guild_icon_url ? (
            <img src={partner.guild_icon_url} alt="" />
          ) : (
            <span>{partner.guild_name.slice(0, 1)}</span>
          )}
          <div>
            <h3>{partner.guild_name}</h3>
            <small>
              {partner.owner_name ? `Owner: ${partner.owner_name} · ` : ""}
              Server ID {partner.guild_id}
            </small>
          </div>
        </div>
        <span className={`partner-portal-status is-${partner.status}`}>{partner.status}</span>
      </header>

      <div className="partner-portal-link">
        <div>
          <span className="panel-kicker">
            {manager ? "Partner link" : partner.active ? "Your official partner link" : "Partner link · inactive"}
          </span>
          <code>{partner.partner_url}</code>
        </div>
        {partner.active && (
          <div className="partner-portal-link-actions">
            <button type="button" className="button button-muted button-small" onClick={() => void copyLink()}>
              {copied ? "Copied" : "Copy link"}
            </button>
            <a className="button button-muted button-small" href={partner.partner_url} target="_blank" rel="noreferrer">
              Open page <Icon name="external" />
            </a>
          </div>
        )}
      </div>

      {partner.active ? (
        <>
          <label className="form-field partner-portal-ad-field">
            <span className="form-label">Ad message for the Niko support server</span>
            <textarea
              rows={7}
              maxLength={maxLength}
              value={message}
              onChange={(event) => setMessage(event.target.value)}
              placeholder={`Write the ad your server wants to show. Include ${partner.partner_url}`}
              aria-invalid={!hasLink}
            />
            <span className={`partner-portal-count${hasLink ? "" : " is-missing"}`}>
              {message.length} / {maxLength} · {hasLink ? "Includes your partner link" : `Must include ${partner.partner_url}`}
            </span>
          </label>
          <div className="partner-portal-actions">
            <button
              type="button"
              className="button button-primary button-small"
              disabled={Boolean(busy) || !canSave}
              onClick={() => void save()}
            >
              {busy === "save" ? "Saving…" : "Save ad"}
            </button>
            <button
              type="button"
              className="button button-muted button-small"
              disabled={Boolean(busy)}
              onClick={() => void republish()}
            >
              {busy === "publish" ? "Publishing…" : partner.published ? "Republish ad" : "Publish ad"}
            </button>
            <span className="partner-portal-published">
              {partner.published ? "Posted in the support server" : "Not posted yet"}
            </span>
          </div>
        </>
      ) : (
        <p className="partner-portal-revoked-note">
          {partner.status === "revoked"
            ? "This partnership is revoked. The ad is hidden, the partner link is paused, and partner benefits are off."
            : "This partnership is not active yet. The ad and partner link stay paused until it is activated."}
        </p>
      )}

      {feedback && (
        <p className={feedbackWarning ? "notice warning" : "form-hint partner-portal-feedback"} role="status">
          {feedback}
        </p>
      )}
      {error && <p className="form-error" role="alert">{error}</p>}

      {manager && (
        <div className="partner-portal-manager-row">
          <span className="partner-portal-published">
            Partner benefit: {partner.premium_discount_percent}% off Premium · Priority support {partner.priority_support ? "on" : "off"}
          </span>
          {partner.active ? (
            <button type="button" className="button button-small button-danger" disabled={Boolean(busy)} onClick={() => setConfirmRevoke(true)}>
              Revoke
            </button>
          ) : (
            <button type="button" className="button button-small button-muted" disabled={Boolean(busy)} onClick={() => void setStatus("active")}>
              Restore
            </button>
          )}
        </div>
      )}

      <ConfirmDialog
        open={confirmRevoke}
        title="Revoke this partnership"
        body={`${partner.guild_name} loses priority support and the Premium discount. The support-server ad is removed and their partner link stops working.`}
        confirmLabel="Revoke partnership"
        cancelLabel="Cancel"
        danger
        onConfirm={() => void setStatus("revoked")}
        onCancel={() => setConfirmRevoke(false)}
      />
    </article>
  );
}

export function PartnerPortalPage() {
  const { t } = useStrings("dashboard");
  const [auth, setAuth] = useState<AuthStatus | null>(null);
  const [me, setMe] = useState<PartnerMe | null>(null);
  const [staffRole, setStaffRole] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [guildId, setGuildId] = useState("");
  const [slug, setSlug] = useState("");
  const [ownerId, setOwnerId] = useState("");
  const [notes, setNotes] = useState("");
  const [inviteBusy, setInviteBusy] = useState(false);
  const [inviteError, setInviteError] = useState("");
  const [inviteFeedback, setInviteFeedback] = useState("");

  const loadPartner = useCallback(async () => {
    const partnerMe = await getPartnerMe();
    setMe(partnerMe);
  }, []);

  useEffect(() => {
    let active = true;
    getAuth()
      .then(async (authStatus) => {
        if (!active) return;
        setAuth(authStatus);
        if (!authStatus.authenticated) return;
        const [partnerMe, staffStatus] = await Promise.all([
          getPartnerMe(),
          getStaffMe().catch(() => null),
        ]);
        if (!active) return;
        setMe(partnerMe);
        setStaffRole(staffStatus?.role || null);
      })
      .catch((reason) => {
        if (active) setError(reason instanceof Error ? reason.message : "The partner portal is unavailable.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => { active = false; };
  }, []);

  const invite = async () => {
    if (!auth?.csrf_token || inviteBusy || !me) return;
    setInviteError("");
    setInviteFeedback("");
    const cleanGuild = guildId.trim();
    const cleanSlug = slug.trim().toLowerCase();
    const cleanOwner = ownerId.trim();
    if (!/^\d{1,22}$/.test(cleanGuild)) {
      setInviteError("Enter the partner server ID.");
      return;
    }
    if (cleanSlug.length < 2 || cleanSlug.length > 32 || !/^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$/.test(cleanSlug)) {
      setInviteError("Use 2-32 lowercase letters, numbers, or hyphens, with no hyphen at either end.");
      return;
    }
    if (cleanOwner && !/^\d{1,22}$/.test(cleanOwner)) {
      setInviteError("Owner ID must be a number.");
      return;
    }
    setInviteBusy(true);
    try {
      const result = await createPartner({
        guild_id: cleanGuild,
        slug: cleanSlug,
        owner_id: cleanOwner || undefined,
        notes: notes.trim() || undefined,
      }, auth.csrf_token);
      setInviteFeedback(
        result.warning ||
          `Approved ${result.partner.guild_name}. Their link is ${result.partner.partner_url}.`,
      );
      setGuildId("");
      setSlug("");
      setOwnerId("");
      setNotes("");
      await loadPartner();
    } catch (reason) {
      setInviteError(reason instanceof Error ? reason.message : "The partner could not be created.");
    } finally {
      setInviteBusy(false);
    }
  };

  const shell = (content: React.ReactNode) => (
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
      partnerAccess
    >
      {content}
    </DashboardShell>
  );

  if (loading) return <div className="dashboard-state"><div className="loading-ring" /><p>Opening the partner portal…</p></div>;
  if (!auth && !error) return <div className="dashboard-state"><div className="loading-ring" /><p>{t("auth.connecting")}</p></div>;
  if (error) {
    return (
      <AuthScreen
        mark="!"
        eyebrow="Partner portal"
        title={<>Portal <em>unavailable.</em></>}
        description={error}
        back={{ label: t("auth.back"), onClick: () => navigate("/") }}
      >
        <button className="button button-primary full-width" type="button" onClick={() => window.location.reload()}>
          Try again <Icon name="arrow" />
        </button>
      </AuthScreen>
    );
  }
  if (!auth) return <div className="dashboard-state"><div className="loading-ring" /><p>{t("auth.connecting")}</p></div>;
  if (!auth.authenticated) {
    return (
      <AuthScreen
        eyebrow="Partner portal"
        title={<>Our partners <em>do more.</em></>}
        description="Sign in with Discord to open your partner portal."
        back={{ label: t("auth.back"), onClick: () => navigate("/") }}
      >
        <DiscordSignIn next={currentPath()} available={auth.oauth_available} />
      </AuthScreen>
    );
  }
  if (!me?.partner) {
    return (
      <AuthScreen
        mark={<Icon name="lock" />}
        eyebrow="Partner portal"
        title={<>Invite-only <em>partners.</em></>}
        description="This page is only for owners of official Niko partner servers and the partnerships team. Partnerships are invite-only, so there is no application form."
        back={{ label: t("auth.back"), onClick: () => navigate("/") }}
      >
        <a className="button button-primary full-width" href={siteHref("/discord")}>
          Visit the support server <Icon name="arrow" />
        </a>
      </AuthScreen>
    );
  }

  const csrf = auth.csrf_token || "";
  const maxLength = me.max_ad_length || 1500;
  const partnerOrigin = (me.partner_origin || "https://partner.nikobot.cc").replace(/\/+$/, "");
  const adLive = me.partners.some((partner) => partner.active && partner.published);
  const adReady = me.partners.some((partner) => partner.active);
  const adTag = me.partners.length === 0
    ? "Included"
    : adLive ? "Live" : adReady ? "Ready to publish" : "Paused";
  const slugPreview = slug.trim().toLowerCase() || "your-slug";

  return shell(
    <DeveloperPage
      eyebrow="Invite-only partner program"
      title="Partner portal"
      text="Choose the ad that appears in Niko's support server, copy your official partner link, and manage the benefits your server gets as an invited partner."
      actions={
        <a className="button button-muted" href={siteHref("/discord")} target="_blank" rel="noreferrer">
          Support server <Icon name="external" />
        </a>
      }
    >
      <SettingCards className="partner-portal-benefits">
        <SettingCard
          title="Priority support"
          hint="Tickets opened in your server, or by your server owner, are marked for partner priority for the Niko team."
          action={<span className="partner-portal-benefit-tag">Included</span>}
        />
        <SettingCard
          title={`${me.discount_percent}% off Niko Premium`}
          hint="Applied automatically at checkout on every term. If a sale is running, the better discount applies; discounts do not stack."
          action={<span className="partner-portal-benefit-tag">Included</span>}
        />
        <SettingCard
          title="Support-server ad"
          hint="Your ad appears in the partners channel of the Niko support server. You write the message here; it must include your partner link."
          action={<span className="partner-portal-benefit-tag">{adTag}</span>}
        />
      </SettingCards>

      <section className="dash-panel settings-panel">
        <SectionTitle
          label={me.manager ? "Partnerships team" : "Your server"}
          title={me.manager
            ? `${me.partners.length} partner${me.partners.length === 1 ? "" : "s"}`
            : "Your partnership"}
          detail={me.manager
            ? "Approve or pause partner servers. Revoking removes the support-server ad and pauses the link and benefits."
            : "Edit your support-server ad, copy your partner link, and check that your ad is posted."}
          icon="users"
        />
        {me.partners.length === 0 ? (
          <p className="empty-state">
            {me.manager ? "No partners have been approved yet." : "No partner records are linked to this account."}
          </p>
        ) : (
          <div className="partner-portal-list">
            {me.partners.map((partner) => (
              <PartnerAdCard
                key={partner.guild_id}
                partner={partner}
                csrfToken={csrf}
                manager={me.manager}
                maxLength={maxLength}
                onChanged={loadPartner}
              />
            ))}
          </div>
        )}
      </section>

      {me.manager && (
        <section className="dash-panel settings-panel">
          <SectionTitle
            label="Partnerships team"
            title="Invite a partner"
            detail="Approve a server by issuing a permanent slug and official link. Niko must already be in the server."
            icon="plus"
          />
          <div className="partner-portal-invite-form">
            <div className="form-grid">
              <Field label="Server ID" hint="The Discord server ID. Niko must already be in the server.">
                <input value={guildId} onChange={(event) => setGuildId(event.target.value)} inputMode="numeric" placeholder="Discord server ID" />
              </Field>
              <Field label="Partner slug" hint="2-32 lowercase letters, numbers, or hyphens, with no hyphen at either end.">
                <input value={slug} onChange={(event) => setSlug(event.target.value.toLowerCase())} placeholder="for example cozy-hub" maxLength={32} />
              </Field>
              <Field label="Owner ID (optional)" hint="Leave blank to use the server owner.">
                <input value={ownerId} onChange={(event) => setOwnerId(event.target.value)} inputMode="numeric" placeholder="Defaults to the server owner" />
              </Field>
              <Field label="Internal notes (optional)">
                <input value={notes} onChange={(event) => setNotes(event.target.value)} placeholder="Who invited them, context…" />
              </Field>
            </div>
            <p className="form-hint">
              Link preview: <code>{partnerOrigin}/{slugPreview}</code>
            </p>
            {inviteFeedback && <p className="form-hint" role="status">{inviteFeedback}</p>}
            {inviteError && <p className="form-error" role="alert">{inviteError}</p>}
            <button
              type="button"
              className="button button-primary"
              disabled={inviteBusy || !guildId.trim() || !slug.trim()}
              onClick={() => void invite()}
            >
              {inviteBusy ? "Approving…" : "Approve partner"}
            </button>
          </div>
        </section>
      )}
    </DeveloperPage>
  );
}
