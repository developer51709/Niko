import { useCallback, useEffect, useId, useRef, useState } from "react";
import type { CSSProperties, ReactNode } from "react";
import { createPortal } from "react-dom";
import { getOwnerLocaleDetail, getOwnerLocales, setOwnerLocaleAutoSync, setOwnerLocaleTranslationCard, syncOwnerLocales } from "../../api";
import { type Translate, useStrings } from "../../i18n";
import type { OwnerLocaleDetail, OwnerLocalePage, OwnerLocales } from "../../types";
import { notifyError, notifySuccess } from "../../utils/toast";
import { useBetaPopupValue } from "../BetaPopup";
import { Icon } from "../Icon";
import { LoadingCard } from "../LoadingCard";

const TOAST_KEY = "owner-locales";

function percent(done: number, total: number) {
  return total ? Math.round((done / total) * 1000) / 10 : 0;
}

function ago(timestamp: number | null | undefined, t: Translate) {
  if (!timestamp) return t("owner.never");
  const seconds = Math.max(0, Math.round(Date.now() / 1000 - timestamp));
  if (seconds < 60) return t("owner.justNow");
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return t("owner.minutesAgo", { count: minutes });
  return t("owner.hoursAgo", { count: Math.floor(minutes / 60) });
}

/**
 * A smooth disclosure: the body stays mounted so the grid-row can ease between
 * 0fr and 1fr, while `visibility` keeps the closed controls out of the tab
 * order and the reader's reach.
 */
function Disclosure({
  className,
  toggleClassName,
  header,
  children,
}: {
  className: string;
  toggleClassName: string;
  header: ReactNode;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const bodyId = useId();
  return (
    <div className={`${className}${open ? " is-open" : ""}`}>
      <button
        type="button"
        className={toggleClassName}
        aria-expanded={open}
        aria-controls={bodyId}
        onClick={() => setOpen((value) => !value)}
      >
        {header}
      </button>
      <div className="owner-disclosure-panel" id={bodyId} aria-hidden={!open}>
        <div className="owner-disclosure-inner">{children}</div>
      </div>
    </div>
  );
}

/** One collapsible slice of the catalogue card, with its own count in the header. */
function Fold({
  title,
  meta,
  children,
}: {
  title: string;
  meta: string;
  children: ReactNode;
}) {
  return (
    <Disclosure
      className="owner-fold"
      toggleClassName="owner-fold-toggle"
      header={(
        <>
          <Icon name="chevron" className="owner-fold-arrow" />
          <span className="owner-fold-title">{title}</span>
          <span className="owner-fold-meta">{meta}</span>
        </>
      )}
    >
      <div className="owner-fold-body">{children}</div>
    </Disclosure>
  );
}

type DetailTarget = {
  kind: "site" | "bot";
  page: string;
  language: string;
};

/**
 * One collapsible card per catalogue, with a one-line overview.
 *
 * Bot catalogues and website pages are counted the same way — English keys per
 * file, translated keys per language — so both families share this list. The
 * overview answers "is this one done?" without opening anything; the body then
 * gives each language its own bar, and clicking a language opens its details
 * and missing keys.
 */
function CatalogueList({
  kind,
  rows,
  languages,
  t,
  onOpenLanguage,
}: {
  kind: "site" | "bot";
  rows: OwnerLocalePage[];
  languages: { code: string }[];
  t: Translate;
  onOpenLanguage: (target: DetailTarget) => void;
}) {
  return (
    <div className="owner-catalogue-list">
      {rows.map((row) => {
        const covered = languages.reduce((sum, language) => sum + (row.languages[language.code] ?? 0), 0);
        const finished = languages.filter(
          (language) => row.keys > 0 && (row.languages[language.code] ?? 0) >= row.keys,
        ).length;
        const overall = row.keys && languages.length
          ? Math.round((covered / (row.keys * languages.length)) * 100)
          : 0;
        return (
          <Disclosure
            className="owner-catalogue"
            toggleClassName="owner-catalogue-toggle"
            key={row.page}
            header={(
              <>
                <Icon name="chevron" className="owner-catalogue-arrow" />
                <span className="owner-catalogue-name">{row.page}</span>
                <span className="owner-catalogue-overview">
                  <span className="owner-language-meter" aria-hidden="true">
                    <span style={{ width: `${overall ? Math.max(1.5, overall) : 0}%` }} />
                  </span>
                  <small>
                    {t("owner.locales.cardKeys", { count: row.keys })} · {t("owner.locales.cardLanguages", { done: finished, total: languages.length })}
                  </small>
                </span>
                <strong className={`owner-catalogue-percent${overall >= 100 ? " is-complete" : ""}`}>{overall}%</strong>
              </>
            )}
          >
            <ul className="owner-catalogue-langs">
              {languages.map((language, index) => {
                const done = row.languages[language.code] ?? 0;
                const share = percent(done, row.keys);
                const tone = !done ? "" : done >= row.keys ? "is-complete" : "is-partial";
                return (
                  <li key={language.code} className={tone} style={{ "--row": index } as CSSProperties}>
                    <button
                      type="button"
                      className="owner-catalogue-lang"
                      aria-label={t("owner.locales.detail.open", { name: row.page, language: language.code })}
                      onClick={() => onOpenLanguage({ kind, page: row.page, language: language.code })}
                    >
                      <span className="owner-catalogue-code">{language.code}</span>
                      <span className="owner-language-meter" aria-hidden="true">
                        <span style={{ width: `${done ? Math.max(1.5, share) : 0}%` }} />
                      </span>
                      <strong>{done ? `${share}%` : "—"}</strong>
                      <small>{done} / {row.keys}</small>
                      <Icon name="chevron" className="owner-catalogue-lang-arrow" />
                    </button>
                  </li>
                );
              })}
            </ul>
          </Disclosure>
        );
      })}
    </div>
  );
}

/** The popup that lists one catalogue's files, coverage and missing keys. */
function LocaleDetailDialog({
  target,
  closing,
  onClose,
  t,
}: {
  target: DetailTarget;
  closing: boolean;
  onClose: () => void;
  t: Translate;
}) {
  const titleId = useId();
  const closeRef = useRef<HTMLButtonElement>(null);
  const modalRef = useRef<HTMLElement>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const [detail, setDetail] = useState<OwnerLocaleDetail | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    setDetail(null);
    getOwnerLocaleDetail(target.kind, target.page, target.language)
      .then((result) => {
        if (active) setDetail(result.detail);
      })
      .catch((reason) => {
        if (active) setError(reason instanceof Error ? reason.message : t("owner.locales.detail.failed"));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => { active = false; };
  }, [target.kind, target.page, target.language, reloadKey]);

  useEffect(() => {
    const previousFocus = document.activeElement instanceof HTMLElement
      ? document.activeElement
      : null;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const handle = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onCloseRef.current();
        return;
      }
      if (event.key !== "Tab") return;
      const root = modalRef.current;
      if (!root) return;
      const focusable = Array.from(root.querySelectorAll<HTMLElement>(
        'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
      )).filter((element) => element.getClientRects().length > 0);
      if (!focusable.length) {
        event.preventDefault();
        return;
      }
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener("keydown", handle);
    closeRef.current?.focus({ preventScroll: true });
    return () => {
      document.removeEventListener("keydown", handle);
      document.body.style.overflow = previousOverflow;
      if (previousFocus?.isConnected) previousFocus.focus({ preventScroll: true });
    };
  }, []);

  return createPortal(
    <div
      className={`modal-backdrop owner-locale-backdrop${closing ? " is-closing" : ""}`}
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <section
        ref={modalRef}
        className={`modal-card owner-locale-modal${closing ? " is-closing" : ""}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        onMouseDown={(event) => event.stopPropagation()}
      >
        <div className="panel-heading">
          <div>
            <span className="popup-media" aria-hidden="true">
              <Icon name={target.kind === "bot" ? "guild_ai" : "grid"} size={22} />
            </span>
            <span className="panel-kicker">
              {t(target.kind === "bot" ? "owner.locales.detail.botKicker" : "owner.locales.detail.siteKicker")}
            </span>
            <h3 id={titleId}>
              {t("owner.locales.detail.title", { name: target.page, language: target.language.toUpperCase() })}
            </h3>
            <p>{t("owner.locales.detail.body")}</p>
          </div>
          <button
            ref={closeRef}
            type="button"
            className="dialog-close"
            onClick={onClose}
            aria-label={t("owner.locales.detail.close")}
            title={t("owner.locales.detail.close")}
          >
            <Icon name="close" />
          </button>
        </div>

        {loading ? (
          <div className="owner-locale-loading" role="status">
            <span className="loading-ring" />
            <p>{t("owner.locales.detail.loading")}</p>
          </div>
        ) : error || !detail ? (
          <div className="owner-locale-loading">
            <p>{error || t("owner.locales.detail.failed")}</p>
            <button type="button" className="button button-muted" onClick={() => setReloadKey((value) => value + 1)}>
              {t("owner.locales.detail.retry")}
            </button>
          </div>
        ) : (
          <div className="owner-locale-body">
            <div className="owner-locale-stats">
              <div>
                <span>{t("owner.locales.detail.keys")}</span>
                <strong>{detail.keys}</strong>
              </div>
              <div>
                <span>{t("owner.locales.detail.translated")}</span>
                <strong>{detail.translated}</strong>
              </div>
              <div className={detail.missing_count ? "is-missing" : "is-complete"}>
                <span>{t("owner.locales.detail.missing")}</span>
                <strong>{detail.missing_count}</strong>
              </div>
              <div className={detail.percent >= 100 ? "is-complete" : ""}>
                <span>{t("owner.locales.detail.coverage")}</span>
                <strong>{detail.percent}%</strong>
              </div>
            </div>

            <section className="owner-locale-section">
              <div className="owner-locale-section-head">
                <h4>{t("owner.locales.detail.files")}</h4>
                <span>{detail.language.toUpperCase()}</span>
              </div>
              {!detail.has_file && <p className="owner-locale-file-note">{t("owner.locales.detail.noFile")}</p>}
              {detail.files.length > 0 && (
                <ul className="owner-locale-files">
                  {detail.files.map((path) => <li key={path}>{path}</li>)}
                </ul>
              )}
            </section>

            <section className="owner-locale-section">
              <div className="owner-locale-section-head">
                <h4>{t("owner.locales.detail.missingTitle")}</h4>
                <span>{t("owner.locales.detail.missingCount", { count: detail.missing_count })}</span>
              </div>
              {detail.missing.length === 0 ? (
                <p className="owner-locale-complete">{t("owner.locales.detail.missingNone")}</p>
              ) : (
                <ul className="owner-locale-missing">
                  {detail.missing.map((entry) => (
                    <li key={entry.key}>
                      <code>{entry.key}</code>
                      <span><b>{t("owner.locales.detail.source")}:</b> {entry.source}</span>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          </div>
        )}
      </section>
    </div>,
    document.body,
  );
}

/**
 * The owner's live view of the site's catalogues.
 *
 * Reads the same merge the public `/status` page uses, so the numbers here and
 * there can never disagree, and says plainly whether they describe beta's
 * working copy or this deployment's build.
 */
export function LocaleSyncView({ csrfToken }: { csrfToken?: string }) {
  const { t } = useStrings("staff");
  const [data, setData] = useState<OwnerLocales | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [panelBusy, setPanelBusy] = useState(false);
  const [autoBusy, setAutoBusy] = useState(false);
  const [detailTarget, setDetailTarget] = useState<DetailTarget | null>(null);
  const detailPopup = useBetaPopupValue(detailTarget);
  const shownDetailTarget = detailPopup.value;

  const load = useCallback(async () => {
    try {
      setData(await getOwnerLocales());
      setError("");
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const sync = async () => {
    setBusy(true);
    try {
      const next = await syncOwnerLocales(csrfToken);
      setData(next);
      notifySuccess(t("owner.locales.synced"), TOAST_KEY);
    } catch (exc) {
      notifyError(exc instanceof Error ? exc.message : String(exc), TOAST_KEY);
    } finally {
      setBusy(false);
    }
  };

  if (error && !data) {
    return (
      <div className="owner-view">
        <div className="owner-empty">
          <p>{error}</p>
          <button type="button" className="button button-muted" onClick={() => void load()}>{t("owner.retry")}</button>
        </div>
      </div>
    );
  }

  if (!data) {
    return <div className="owner-view"><LoadingCard message={t("owner.loading")} /></div>;
  }

  const live = data.source?.mode === "beta";
  const autoOn = data.auto_sync ?? true;
  const languages = [...data.coverage].sort((a, b) => b.percent - a.percent);
  // The card is drawn by the bot, so this switch records the owner's intent; the
  // panel picks it up on its next refresh, which is why nothing here polls it.
  const cardOn = data.status_panel?.translation_card ?? false;

  const toggleAuto = async () => {
    setAutoBusy(true);
    try {
      const next = await setOwnerLocaleAutoSync(!autoOn, csrfToken);
      setData(next);
      notifySuccess(
        t(next.auto_sync === false ? "owner.locales.autoDisabled" : "owner.locales.autoEnabled"),
        TOAST_KEY,
      );
    } catch (exc) {
      notifyError(exc instanceof Error ? exc.message : String(exc), TOAST_KEY);
    } finally {
      setAutoBusy(false);
    }
  };

  const toggleCard = async () => {
    setPanelBusy(true);
    try {
      const next = await setOwnerLocaleTranslationCard(!cardOn, csrfToken);
      setData(next);
      notifySuccess(t(next.status_panel?.translation_card ? "owner.locales.panelEnabled" : "owner.locales.panelDisabled"), TOAST_KEY);
    } catch (exc) {
      notifyError(exc instanceof Error ? exc.message : String(exc), TOAST_KEY);
    } finally {
      setPanelBusy(false);
    }
  };

  return (
    <>
      <div className="owner-view">
        <header className="staff-guilds-heading">
          <div>
            <span className="panel-kicker">{t("owner.locales.kicker")}</span>
            <h2>{t("owner.locales.title")}</h2>
            <p>{t("owner.locales.body")}</p>
          </div>
          <div className="staff-guild-count">
            <strong>{data.languages.length}</strong>
            <span>{t("owner.locales.languageCount", { keys: data.total_keys + (data.bot_total_keys ?? 0) })}</span>
          </div>
        </header>

        <section className="owner-card">
          <div className="owner-card-head">
            <div>
              <span className="panel-kicker">{t("owner.locales.sourceKicker")}</span>
              <h3>{live ? t("owner.locales.liveTitle") : t("owner.locales.localTitle")}</h3>
              <p>
                {live
                  ? t("owner.locales.liveBody", { origin: data.origin ?? "beta", age: data.source?.age_seconds ?? 0 })
                  : data.configured
                    ? t("owner.locales.fallbackBody", { error: data.source?.error ?? t("owner.locales.noAnswer") })
                    : t("owner.locales.buildBody")}
              </p>
            </div>
            <div className="owner-card-actions">
              <span className={`owner-chip${live ? " is-live" : ""}`}>{live ? t("owner.locales.liveChip") : t("owner.locales.buildChip")}</span>
              {data.configured && (
                <button type="button" className="button button-muted" onClick={() => void sync()} disabled={busy}>
                  <Icon name="spark" /> {busy ? t("owner.locales.syncing") : t("owner.locales.sync")}
                </button>
              )}
            </div>
          </div>
          <dl className="owner-facts">
            <div><dt>{t("owner.locales.beta")}</dt><dd>{data.origin ?? t("owner.locales.unset")}</dd></div>
            <div><dt>{t("owner.locales.scanned")}</dt><dd>{ago(data.generated_at, t)}</dd></div>
            <div><dt>{t("owner.locales.pages")}</dt><dd>{data.pages.length}</dd></div>
            <div><dt>{t("owner.locales.botCatalogues")}</dt><dd>{data.bot?.length ?? 0}</dd></div>
            <div><dt>{t("owner.locales.keys")}</dt><dd>{data.total_keys + (data.bot_total_keys ?? 0)}</dd></div>
            <div>
              <dt>{t("owner.locales.botSyncLabel")}</dt>
              <dd>
                {data.bot_sync?.files
                  ? t("owner.locales.botSyncLive", { count: data.bot_sync.files })
                  : t("owner.locales.botSyncNone")}
              </dd>
            </div>
          </dl>
        </section>

        {data.configured && (
          <section className="owner-card">
            <div className="owner-card-head">
              <div>
                <span className="panel-kicker">{t("owner.locales.autoKicker")}</span>
                <h3>{t("owner.locales.autoTitle")}</h3>
                <p>{t("owner.locales.autoBody")}</p>
              </div>
              <div className="owner-card-actions">
                <span className={`owner-chip${autoOn ? " is-live" : ""}`}>
                  {autoOn ? t("owner.locales.autoOn") : t("owner.locales.autoOff")}
                </span>
                <button
                  type="button"
                  role="switch"
                  aria-checked={autoOn}
                  aria-label={t("owner.locales.autoToggle")}
                  className={`owner-switch${autoOn ? " is-on" : ""}`}
                  onClick={() => void toggleAuto()}
                  disabled={autoBusy}
                >
                  <span />
                </button>
              </div>
            </div>
            <p className="owner-card-note">{t("owner.locales.autoHint")}</p>
          </section>
        )}

        <section className="owner-card">
          <div className="owner-card-head">
            <div>
              <span className="panel-kicker">{t("owner.locales.panelKicker")}</span>
              <h3>{t("owner.locales.panelTitle")}</h3>
              <p>{t("owner.locales.panelBody")}</p>
            </div>
            <div className="owner-card-actions">
              <span className={`owner-chip${cardOn ? " is-live" : ""}`}>
                {cardOn ? t("owner.locales.panelShown") : t("owner.locales.panelHidden")}
              </span>
              <button
                type="button"
                role="switch"
                aria-checked={cardOn}
                aria-label={t("owner.locales.panelToggle")}
                className={`owner-switch${cardOn ? " is-on" : ""}`}
                onClick={() => void toggleCard()}
                disabled={panelBusy}
              >
                <span />
              </button>
            </div>
          </div>
          <p className="owner-card-note">{t("owner.locales.panelHint")}</p>
        </section>

        <section className="owner-card">
          <div className="owner-card-head">
            <div>
              <span className="panel-kicker">{t("owner.locales.languagesKicker")}</span>
              <h3>{t("owner.locales.languagesTitle")}</h3>
              <p>{t("owner.locales.languagesBody")}</p>
            </div>
          </div>
          <ul className="owner-language-list">
            {languages.map((row) => {
              // Pages and cogs are counted together in the percentage, so the
              // finished tally has to add both halves up as well.
              const done = (row.complete_pages ?? 0) + (row.complete_bot ?? 0);
              const entries = (row.pages ?? 0) + (row.bot ?? 0);
              return (
                <li key={row.code} className={row.missing === 0 ? "is-complete" : ""}>
                  <span className="owner-language-code">{row.code}</span>
                  <span className="owner-language-name">{row.label}</span>
                  <span className="owner-language-meter" aria-hidden="true"><span style={{ width: `${Math.max(1.5, row.percent)}%` }} /></span>
                  <strong>{row.percent}%</strong>
                  <small>
                    {row.translated} / {row.total}
                    {entries ? ` · ${done}/${entries} ${t("owner.locales.pagesDone")}` : ""}
                  </small>
                </li>
              );
            })}
          </ul>
        </section>

        <section className="owner-card">
          <div className="owner-card-head">
            <div>
              <span className="panel-kicker">{t("owner.locales.cataloguesKicker")}</span>
              <h3>{t("owner.locales.cataloguesTitle")}</h3>
              <p>{t("owner.locales.cataloguesBody")}</p>
            </div>
          </div>
          {/* The two halves of the feed: the bot keeps its strings in each cog's
              ``locales`` folder, the site in its own page folders. They are read
              from the same manifest, so they belong in one card, folded apart. */}
          <Fold
            title={t("owner.locales.botSection")}
            meta={t("owner.locales.catalogueCount", { count: data.bot?.length ?? 0 })}
          >
            <p className="owner-fold-note">{t("owner.locales.botSectionBody")}</p>
            <CatalogueList
              kind="bot"
              rows={data.bot ?? []}
              languages={data.languages}
              t={t}
              onOpenLanguage={setDetailTarget}
            />
          </Fold>
          <Fold
            title={t("owner.locales.siteSection")}
            meta={t("owner.locales.pageCount", { count: data.pages.length })}
          >
            <p className="owner-fold-note">{t("owner.locales.siteSectionBody")}</p>
            <CatalogueList
              kind="site"
              rows={data.pages}
              languages={data.languages}
              t={t}
              onOpenLanguage={setDetailTarget}
            />
          </Fold>
        </section>
      </div>
      {shownDetailTarget && (
        <LocaleDetailDialog
          target={shownDetailTarget}
          closing={detailPopup.closing}
          onClose={() => setDetailTarget(null)}
          t={t}
        />
      )}
    </>
  );
}
