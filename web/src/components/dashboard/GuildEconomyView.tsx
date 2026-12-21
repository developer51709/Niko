import { type FormEvent, useEffect, useState } from "react";
import { ApiError, getGuildEconomy, saveGuildEconomy } from "../../api";
import type { GuildEconomySettings, GuildResources, PremiumSubscription } from "../../types";
import { useStrings } from "../../i18n";
import { navigate } from "../../router";
import { notifyError, notifyLoading, notifySuccess } from "../../utils/toast";
import { Icon } from "../Icon";
import { ChannelSelect } from "./ChannelSelect";
import { ColorPicker } from "./ColorPicker";
import { DashHeading } from "./DashboardViews";
import { Field } from "./FormField";
import { SettingCard, SettingCards } from "./SettingCards";
import { Switch } from "./Switch";

const DEFAULTS: GuildEconomySettings = {
  enabled: false,
  currency_name: "Coins",
  currency_symbol: "🪙",
  starting_balance: 100,
  card_accent: "#c8a882",
  lottery_channel_id: null,
};

type Loaded = {
  settings: GuildEconomySettings;
  premium: PremiumSubscription & { active: boolean };
  active: boolean;
};

function normalise(settings: GuildEconomySettings): GuildEconomySettings {
  return {
    enabled: Boolean(settings.enabled),
    currency_name: settings.currency_name || DEFAULTS.currency_name,
    currency_symbol: settings.currency_symbol || DEFAULTS.currency_symbol,
    starting_balance: Number(settings.starting_balance ?? DEFAULTS.starting_balance),
    card_accent: settings.card_accent || DEFAULTS.card_accent,
    lottery_channel_id: settings.lottery_channel_id ? String(settings.lottery_channel_id) : null,
  };
}

/**
 * Niko Premium: a server's own economy, separate from the global one.
 *
 * Saving needs active premium. After a subscription lapses the saved settings
 * still load here, read-only, with a note that the settings and member progress
 * are kept and come back when premium is renewed.
 */
export function GuildEconomyView({
  guildId,
  resources,
  csrfToken,
}: {
  guildId: string;
  resources: GuildResources | null;
  csrfToken?: string;
}) {
  const { t } = useStrings("dashboard");
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [values, setValues] = useState<GuildEconomySettings>(DEFAULTS);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [attempt, setAttempt] = useState(0);

  const apply = (settings: GuildEconomySettings) => setValues(normalise(settings));

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    getGuildEconomy(guildId)
      .then((data) => {
        if (!active) return;
        setLoaded({ settings: data.settings, premium: data.premium, active: data.active });
        apply(data.settings);
      })
      .catch((reason) => {
        if (active) setError(reason instanceof Error ? reason.message : t("guildEconomy.loadFailed"));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [guildId, attempt]);

  if (loading) {
    return <div className="section-loading" role="status">{t("guildEconomy.loading")}</div>;
  }

  const premiumActive = Boolean(loaded?.premium?.active);
  const premiumUntil = loaded?.premium?.expires_at
    ? new Date(loaded.premium.expires_at.replace(" ", "T") + "Z").toLocaleDateString(undefined, {
        day: "numeric",
        month: "short",
        year: "numeric",
      })
    : null;

  const update = (patch: Partial<GuildEconomySettings>) =>
    setValues((current) => ({ ...current, ...patch }));

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!premiumActive) {
      notifyError(t("guildEconomy.premiumRequired"), "economy-save");
      return;
    }
    if (!/^#[0-9a-fA-F]{6}$/.test(values.card_accent.trim())) {
      notifyError(t("guildEconomy.cardAccentHint"), "economy-save");
      return;
    }
    setSaving(true);
    notifyLoading(t("guildEconomy.saving"), "economy-save");
    saveGuildEconomy(
      guildId,
      {
        enabled: values.enabled,
        currency_name: values.currency_name.trim(),
        currency_symbol: values.currency_symbol.trim(),
        starting_balance: Number(values.starting_balance),
        card_accent: values.card_accent.trim().toLowerCase(),
        lottery_channel_id: values.lottery_channel_id ? String(values.lottery_channel_id) : null,
      },
      csrfToken,
    )
      .then((result) => {
        apply(result.settings);
        setLoaded((current) => (current ? { ...current, settings: result.settings, active: result.active } : current));
        setSaving(false);
        notifySuccess(t("guildEconomy.saved"), "economy-save");
      })
      .catch((reason) => {
        setSaving(false);
        notifyError(reason instanceof Error ? reason.message : t("guildEconomy.saveFailed"), "economy-save");
        if (reason instanceof ApiError && reason.status === 402) {
          getGuildEconomy(guildId)
            .then((data) => {
              setLoaded({ settings: data.settings, premium: data.premium, active: data.active });
              apply(data.settings);
            })
            .catch(() => undefined);
        }
      });
  };

  const previewAmount = Intl.NumberFormat().format(Number(values.starting_balance) || 0);

  return (
    <>
      <DashHeading eyebrow={t("guildEconomy.eyebrow")} title={t("guildEconomy.title")} text={t("guildEconomy.text")} />
      <div className="settings-intro">
        <span className="settings-intro-icon"><Icon name="guild_economy" /></span>
        <div>
          <span className="panel-kicker">{t("guildEconomy.kicker")}</span>
          <strong>{t("guildEconomy.introTitle")}</strong>
          <p>{t("guildEconomy.introText")}</p>
        </div>
        <span className="settings-intro-state"><span className="status-dot" /> {t("settings.perServer")}</span>
      </div>
      {error && (
        <div className="inline-error" role="alert">
          <strong>{t("guildEconomy.loadErrorTitle")}</strong>
          <span>{error}</span>
          <button type="button" className="button button-muted" onClick={() => setAttempt((value) => value + 1)}>
            {t("guildEconomy.retry")}
          </button>
        </div>
      )}
      <form onSubmit={submit} className="settings-stack guild-feature-settings guild-economy-settings">
        <section
          className={`dash-panel settings-panel premium-banner${premiumActive ? " is-active" : ""}`}
          aria-label={t("guildEconomy.premiumLabel")}
        >
          <div className="premium-banner-copy">
            <span className="panel-kicker">{t("guildEconomy.premiumLabel")}</span>
            <strong>
              {premiumActive
                ? t(premiumUntil ? "guildEconomy.premiumActiveUntil" : "guildEconomy.premiumActive", { date: premiumUntil || "" })
                : t("guildEconomy.premiumLapsedTitle")}
            </strong>
            <p>{premiumActive ? t("guildEconomy.premiumActiveText") : t("guildEconomy.premiumLapsedText")}</p>
          </div>
          <button
            type="button"
            className={`button ${premiumActive ? "button-muted" : "button-primary"} button-small`}
            onClick={() => navigate(`/billing?guild=${guildId}`)}
          >
            {t(premiumActive ? "guildEconomy.managePremium" : "guildEconomy.upgrade")}
          </button>
        </section>

        <section className="dash-panel settings-panel">
          <div className="panel-heading settings-section-title">
            <div>
              <span className="panel-kicker">{t("guildEconomy.settingsLabel")}</span>
              <h3>{t("guildEconomy.settingsTitle")}</h3>
              <p>{t("guildEconomy.settingsDetail")}</p>
            </div>
            <span className="panel-icon"><Icon name="guild_economy" /></span>
          </div>

          <SettingCards>
            <SettingCard
              title={t("guildEconomy.enable")}
              hint={t("guildEconomy.enableHint")}
              flags={["premium"]}
              locked={!premiumActive}
              action={
                <Switch
                  checked={values.enabled}
                  disabled={!premiumActive}
                  onCheckedChange={(value) => update({ enabled: value })}
                  aria-label={t("guildEconomy.enable")}
                />
              }
            />
          </SettingCards>

          <div className="economy-preview-card" aria-live="polite">
            <span className="panel-kicker">{t("guildEconomy.previewLabel")}</span>
            <div className="economy-preview-row">
              <span
                className="economy-preview-swatch"
                style={{ background: values.card_accent, borderColor: values.card_accent }}
                aria-hidden="true"
              />
              <strong>{values.currency_symbol} {values.currency_name || t("guildEconomy.currencyName")}</strong>
            </div>
            <span>{t("guildEconomy.previewBalance", { amount: previewAmount })}</span>
          </div>

          <div className="form-grid">
            <Field label={t("guildEconomy.currencyName")} hint={t("guildEconomy.currencyNameHint")}>
              <input
                type="text"
                maxLength={24}
                value={values.currency_name}
                disabled={!premiumActive}
                onChange={(event) => update({ currency_name: event.target.value })}
              />
            </Field>
            <Field label={t("guildEconomy.currencySymbol")} hint={t("guildEconomy.currencySymbolHint")}>
              <input
                type="text"
                maxLength={8}
                value={values.currency_symbol}
                disabled={!premiumActive}
                onChange={(event) => update({ currency_symbol: event.target.value })}
              />
            </Field>
            <Field label={t("guildEconomy.startingBalance")} hint={t("guildEconomy.startingBalanceHint")}>
              <input
                type="number"
                min={0}
                max={1000000000}
                step={1}
                value={values.starting_balance}
                disabled={!premiumActive}
                onChange={(event) => update({ starting_balance: Number(event.target.value) })}
              />
            </Field>
            <Field label={t("guildEconomy.cardAccent")} hint={t("guildEconomy.cardAccentHint")}>
              <ColorPicker
                value={values.card_accent}
                onChange={(hex) => update({ card_accent: hex.startsWith("#") ? hex : `#${hex}` })}
                label={t("guildEconomy.cardAccent")}
                disabled={!premiumActive}
              />
            </Field>
            <Field label={t("guildEconomy.lotteryChannel")} hint={t("guildEconomy.lotteryChannelHint")}>
              <ChannelSelect
                channels={resources?.channels || []}
                value={values.lottery_channel_id || ""}
                placeholder={t("guildEconomy.noLotteryChannel")}
                disabled={!premiumActive}
                onChange={(value) => update({ lottery_channel_id: value || null })}
              />
            </Field>
          </div>

          <div className="setting-footer">
            <span>{premiumActive ? t("guildEconomy.footerNote") : t("guildEconomy.lapsedFooterNote")}</span>
            <button className="button button-primary" type="submit" disabled={saving || !premiumActive}>
              {t(saving ? "guildEconomy.saving" : "guildEconomy.save")}
            </button>
          </div>
        </section>
      </form>
    </>
  );
}
