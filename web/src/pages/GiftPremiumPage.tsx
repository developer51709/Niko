import { useCallback, useEffect, useMemo, useState } from "react";
import { api, ApiError, getAuth } from "../api";
import { CryptoIcon } from "../components/CryptoIcon";
import { Icon } from "../components/Icon";
import { NetworkIcon } from "../components/NetworkIcon";
import { PublicHeader } from "../components/PublicHeader";
import { useStrings } from "../i18n";
import { siteHref } from "../router";

/**
 * Gift checkout on the gift subdomain.
 *
 * A gift is not tied to a server anymore. The buyer picks a term and pays;
 * after the provider confirms, this page shows a gift link the recipient can
 * open to apply premium to any server they are in.
 */

type CryptoNetwork = { code: string; label: string };

type PlanTerm = {
  months: number;
  price_cents: number;
  saving_cents: number;
};

type Plan = {
  price_cents: number;
  currencies: string[];
  networks?: Record<string, CryptoNetwork[]>;
  terms?: PlanTerm[];
  gift: { months: number[]; price_cents_per_month: number };
  methods: { crypto: { enabled: boolean } };
};

type Checkout = {
  order_id: string;
  amount_label: string;
  pay_currency?: string | null;
  pay_amount?: number | null;
  network?: string | null;
  address?: string | null;
  memo?: string | null;
  qr_code?: string | null;
  expires_at?: number | null;
  status_url?: string;
  months?: number;
};

type GiftStatus = {
  paid: boolean;
  months?: number;
  gift_url?: string | null;
};

const CURRENCY_LABELS: Record<string, { name: string; mark: string }> = {
  USDT: { name: "Tether", mark: "₮" },
  ETH: { name: "Ethereum", mark: "Ξ" },
  BTC: { name: "Bitcoin", mark: "₿" },
  BNB: { name: "BNB", mark: "◈" },
  LTC: { name: "Litecoin", mark: "Ł" },
  DOGE: { name: "Dogecoin", mark: "Ð" },
  TRX: { name: "TRON", mark: "◉" },
  XMR: { name: "Monero", mark: "ɱ" },
};

function currencyLabel(code: string) {
  return CURRENCY_LABELS[code] || { name: code, mark: "◈" };
}

function formatCountdown(seconds: number) {
  if (seconds <= 0) return "expired";
  const minutes = Math.floor(seconds / 60);
  const rest = seconds % 60;
  return `${minutes}:${String(rest).padStart(2, "0")}`;
}

function monthLabel(months: number, t: (key: string, values?: Record<string, string | number>) => string) {
  return t(months === 1 ? "months.one" : "months.many", { count: months });
}

export function GiftPremiumPage() {
  const { t } = useStrings("gift");

  const [plan, setPlan] = useState<Plan | null>(null);
  const [months, setMonths] = useState(1);
  const [currency, setCurrency] = useState("USDT");
  const [network, setNetwork] = useState("");
  const [step, setStep] = useState<"setup" | "asset" | "pay" | "done">("setup");
  const [checkout, setCheckout] = useState<Checkout | null>(null);
  const [giftUrl, setGiftUrl] = useState("");
  const [giftedMonths, setGiftedMonths] = useState(1);
  const [error, setError] = useState("");
  const [csrf, setCsrf] = useState("");
  const [authenticated, setAuthenticated] = useState(false);
  const [authChecked, setAuthChecked] = useState(false);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [secondsLeft, setSecondsLeft] = useState<number | null>(null);
  const [copied, setCopied] = useState("");

  const networkOptions = useMemo<CryptoNetwork[]>(
    () => plan?.networks?.[currency] || [],
    [currency, plan],
  );
  const activeNetwork = networkOptions.some((option) => option.code === network)
    ? network
    : networkOptions[0]?.code || "";
  const activeNetworkLabel =
    networkOptions.find((option) => option.code === activeNetwork)?.label || activeNetwork;

  const priceTerms = useMemo<PlanTerm[]>(() => {
    if (plan?.terms?.length) return plan.terms;
    const offered = plan?.gift.months?.length ? plan.gift.months : [1, 3, 6, 12];
    const monthly = plan?.gift.price_cents_per_month || plan?.price_cents || 0;
    return offered.map((count) => ({
      months: count,
      price_cents: monthly * count,
      saving_cents: 0,
    }));
  }, [plan]);
  const termOptions = useMemo(() => priceTerms.map((term) => term.months), [priceTerms]);
  const selectedTerm = useMemo(
    () => priceTerms.find((term) => term.months === months) || priceTerms[0] || null,
    [months, priceTerms],
  );
  const totalCents = selectedTerm?.price_cents ?? 0;
  const termMonths = selectedTerm?.months ?? months;

  const loginHref = useMemo(
    () => `/auth/login?next=${encodeURIComponent(window.location.pathname + window.location.search)}`,
    [],
  );

  const loadPlan = useCallback(async () => {
    try {
      setPlan(await api<Plan>("/api/premium/plans"));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : t("error.unavailable"));
    } finally {
      setLoading(false);
    }
  }, [t]);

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

  useEffect(() => {
    void loadPlan();
    void loadAuth();
  }, [loadPlan, loadAuth]);

  useEffect(() => {
    if (!checkout?.expires_at) {
      setSecondsLeft(null);
      return;
    }
    const tick = () => setSecondsLeft(Math.max(0, Math.floor(checkout.expires_at! - Date.now() / 1000)));
    tick();
    const timer = window.setInterval(tick, 1000);
    return () => window.clearInterval(timer);
  }, [checkout?.expires_at]);

  const refreshStatus = useCallback(async (current: Checkout) => {
    try {
      const result = await api<GiftStatus>(
        current.status_url || `/api/premium/gift/orders/${current.order_id}`,
      );
      if (result.paid && result.gift_url) {
        setGiftUrl(result.gift_url);
        setGiftedMonths(result.months || current.months || months);
        setStep("done");
      }
    } catch {
      // A poll failure is not worth a visible error: the next tick retries.
    }
  }, [months]);

  useEffect(() => {
    if (step !== "pay" || !checkout) return;
    const timer = window.setInterval(() => void refreshStatus(checkout), 6000);
    return () => window.clearInterval(timer);
  }, [checkout, refreshStatus, step]);

  const startCheckout = async () => {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const result = await api<Checkout>("/api/premium/gift/checkout", {
        method: "POST",
        headers: csrf ? { "X-CSRF-Token": csrf } : undefined,
        body: JSON.stringify({ months: termMonths, pay_currency: currency, network: activeNetwork }),
      });
      setCheckout(result);
      setStep("pay");
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 401) {
        setAuthenticated(false);
        setError(t("error.signIn"));
      } else {
        setError(reason instanceof Error ? reason.message : t("error.checkout"));
      }
    } finally {
      setBusy(false);
    }
  };

  const copy = async (value: string, label: string) => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(label);
      window.setTimeout(() => setCopied(""), 1800);
    } catch {
      setError(t("error.copy"));
    }
  };

  const canContinue = Boolean(authenticated && plan?.methods.crypto.enabled);

  return (
    <>
      <PublicHeader page="billing" />
      <main className="billing-page">
        <div className="billing-glow" aria-hidden="true" />
        <section className="billing-card" aria-labelledby="gift-title">
          <header className="billing-head">
            <span className="billing-eyebrow">
              <span className="billing-dot" aria-hidden="true" />
              {t("head.eyebrow")}
            </span>
            <h1 id="gift-title">{t("head.title")}</h1>
            <p>{t("head.body")}</p>
          </header>

          {plan && (
            <div className="billing-price">
              <strong>{`$${(totalCents / 100).toFixed(2)}`}</strong>
              <span>{t("price.forAnyServer", { term: monthLabel(termMonths, t) })}</span>
            </div>
          )}

          {loading && <div className="billing-loading"><span className="loading-ring" /><p>{t("loading")}</p></div>}

          {!loading && step === "setup" && (
            <div className="billing-body">
              <div className="billing-field">
                <span className="billing-label">{t("length.label")}</span>
                <div className="billing-presets" role="radiogroup" aria-label={t("length.aria")}>
                  {termOptions.map((option) => (
                    <button
                      key={option}
                      type="button"
                      role="radio"
                      aria-checked={months === option}
                      className={`billing-preset${months === option ? " is-selected" : ""}`}
                      onClick={() => setMonths(option)}
                    >
                      {t("length.months", { count: option })}
                    </button>
                  ))}
                </div>
                {selectedTerm && selectedTerm.saving_cents > 0 && (
                  <p className="billing-hint">
                    {t("price.saving", { amount: `$${(selectedTerm.saving_cents / 100).toFixed(2)}` })}
                  </p>
                )}
              </div>

              <div className="billing-field">
                <span className="billing-label">{t("perks.sameTitle")}</span>
                <p className="billing-hint">{t("perks.sameBody")}</p>
              </div>

              {authChecked && !authenticated && (
                <p className="billing-hint">
                  <a href={loginHref}>{t("server.signIn")}</a> {t("server.signInAfter")}
                </p>
              )}
              <button
                type="button"
                className="billing-primary"
                onClick={() => setStep("asset")}
                disabled={!canContinue}
              >
                {t("action.continue")}
                <Icon name="arrow" />
              </button>
              {!plan?.methods.crypto.enabled && (
                <p className="billing-error" role="alert">{t("methods.unconfigured")}</p>
              )}
              {error && <p className="billing-error" role="alert">{error}</p>}
            </div>
          )}

          {!loading && step === "asset" && (
            <div className="billing-body">
              <div className="billing-step-head">
                <button type="button" className="billing-back" onClick={() => { setStep("setup"); setError(""); }}>
                  ← {t("step.back")}
                </button>
                <span className="billing-step-count">{t("step.count")}</span>
              </div>
              <div className="billing-summary">
                <div>
                  <span className="billing-label">{t("step.paying")}</span>
                  <strong>{`$${(totalCents / 100).toFixed(2)} USD`}</strong>
                </div>
                <div>
                  <span className="billing-label">{t("step.giftFor")}</span>
                  <strong>{t("step.giftAnyServer")}</strong>
                </div>
              </div>
              <span className="billing-label">{t("asset.currency")}</span>
              <div className="billing-assets" role="radiogroup" aria-label={t("asset.currencyAria")}>
                {(plan?.currencies || Object.keys(CURRENCY_LABELS)).map((code) => {
                  const meta = currencyLabel(code);
                  return (
                    <button
                      key={code}
                      type="button"
                      role="radio"
                      aria-checked={currency === code}
                      className={`billing-asset${currency === code ? " is-selected" : ""}`}
                      onClick={() => {
                        setCurrency(code);
                        setNetwork("");
                      }}
                    >
                      <span className="billing-asset-mark" aria-hidden="true">
                        <CryptoIcon code={code} fallback={meta.mark} />
                      </span>
                      <strong>{code}</strong>
                      <small>{meta.name}</small>
                    </button>
                  );
                })}
              </div>
              {networkOptions.length > 0 && (
                <div className="billing-networks-block">
                  <span className="billing-label">{t("asset.network")}</span>
                  <div className="billing-networks" role="radiogroup" aria-label={t("asset.networkAria")}>
                    {networkOptions.map((option) => (
                      <button
                        key={option.code}
                        type="button"
                        role="radio"
                        aria-checked={activeNetwork === option.code}
                        className={`billing-network${activeNetwork === option.code ? " is-selected" : ""}`}
                        onClick={() => setNetwork(option.code)}
                      >
                        <NetworkIcon network={option.code} fallback="◈" />
                        <span>{option.label}</span>
                      </button>
                    ))}
                  </div>
                </div>
              )}
              <p className="billing-network-warning">
                <Icon name="alert" />
                <span>
                  {t("warn.send")} <strong>{currency}</strong> {t("warn.onlyOn")}{" "}
                  <strong>{activeNetworkLabel || t("warn.quotedAfter")}</strong>{t("warn.otherNetwork")}
                </span>
              </p>
              {error && <p className="billing-error" role="alert">{error}</p>}
              <button type="button" className="billing-primary" onClick={() => void startCheckout()} disabled={busy}>
                {busy ? t("action.quoting") : t("action.payWith", { currency })}
                <Icon name="arrow" />
              </button>
              <p className="billing-fineprint">{t("fineprint.quote", { currency })}</p>
            </div>
          )}

          {!loading && step === "pay" && checkout && (
            <div className="billing-body">
              <div className="billing-step-head">
                <span className="billing-live"><span className="billing-dot" />{t("pay.waiting")}</span>
                {secondsLeft !== null && (
                  <span className={`billing-countdown${secondsLeft < 300 ? " is-late" : ""}`}>
                    {t("pay.countdown", { time: formatCountdown(secondsLeft) })}
                  </span>
                )}
              </div>
              <div className="billing-quote">
                <div className="billing-quote-amount">
                  <span className="billing-label">{t("pay.sendExactly")}</span>
                  <strong>
                    <CryptoIcon code={checkout.pay_currency || currency} />
                    {checkout.pay_amount ?? "—"} {checkout.pay_currency || currency}
                  </strong>
                  <small>
                    {checkout.amount_label}
                    {checkout.network ? ` · ${checkout.network}` : ""}
                  </small>
                </div>
                {checkout.qr_code && (
                  <img className="billing-qr" src={checkout.qr_code} alt={t("pay.qrAlt", { currency: checkout.pay_currency || currency })} />
                )}
              </div>
              <div className="billing-address">
                <span className="billing-label">{t("pay.address")}</span>
                <code>{checkout.address || t("pay.addressMissing")}</code>
                {checkout.address && (
                  <button type="button" className="billing-copy" onClick={() => void copy(checkout.address!, "address")}>
                    {copied === "address" ? t("pay.copied") : t("pay.copy")}
                  </button>
                )}
              </div>
              {checkout.memo && (
                <p className="billing-hint"><strong>{t("pay.memo")}</strong> {checkout.memo}</p>
              )}
              <p className="billing-network-warning">
                <Icon name="alert" />
                <span>
                  {t("warn.send")} <strong>{checkout.pay_currency || currency}</strong> {t("warn.onlyOn")}{" "}
                  <strong>{checkout.network || activeNetworkLabel}</strong>{t("warn.transferOther")}
                </span>
              </p>
              {error && <p className="billing-error" role="alert">{error}</p>}
              <button type="button" className="billing-primary" onClick={() => void refreshStatus(checkout)}>
                {t("pay.checkNow")}
                <Icon name="refresh" />
              </button>
              <p className="billing-fineprint">{t("fineprint.status")}</p>
            </div>
          )}

          {!loading && step === "done" && (
            <div className="billing-body billing-done">
              <span className="billing-done-mark" aria-hidden="true"><Icon name="check" /></span>
              <h2>{t("done.linkTitle")}</h2>
              <p>{t("done.linkBody", { term: monthLabel(giftedMonths, t) })}</p>
              <div className="billing-address">
                <span className="billing-label">{t("done.linkLabel")}</span>
                <code>{giftUrl}</code>
                <button type="button" className="billing-copy" onClick={() => void copy(giftUrl, "gift")}>
                  {copied === "gift" ? t("done.copiedLink") : t("done.copyLink")}
                </button>
              </div>
              <p className="billing-hint">{t("done.linkHint")}</p>
              <div className="billing-done-actions">
                <button
                  type="button"
                  className="billing-primary"
                  onClick={() => {
                    setCheckout(null);
                    setGiftUrl("");
                    setError("");
                    setStep("setup");
                  }}
                >
                  {t("done.giftAnother")}
                  <Icon name="arrow" />
                </button>
                <button type="button" className="billing-ghost" onClick={() => window.location.assign(siteHref("/"))}>
                  {t("done.back")}
                </button>
              </div>
            </div>
          )}

          <footer className="billing-foot">
            <span>{t("foot.oxapay")}</span>
            <span aria-hidden="true">·</span>
            <span>{t("foot.fal")}</span>
          </footer>
        </section>
      </main>
    </>
  );
}
