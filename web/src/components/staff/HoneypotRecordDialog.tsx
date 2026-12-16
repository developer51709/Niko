import { useEffect, useRef, useState } from "react";
import { getOwnerHoneypotRecords } from "../../api";
import { useStrings } from "../../i18n";
import { formatNumber } from "../../utils/format";
import type { HoneypotRecordsResponse } from "../../types";
import { AnimatedDetails } from "../AnimatedDetails";
import { Icon } from "../Icon";
import { useBetaPopupDismiss } from "../BetaPopup";

/**
 * The timeline of one address's visits.
 *
 * It opens from a hit card's context menu and reads the record file the page
 * can pause. Each row is one request: when, what was asked for, what came back,
 * and the headers the address sent — the part a honeypot hit alone cannot
 * explain.
 */
export function HoneypotRecordDialog({
  ip,
  onClose,
}: {
  ip: string;
  onClose: () => void;
}) {
  const { t } = useStrings("staff");
  const [payload, setPayload] = useState<HoneypotRecordsResponse | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const closeRef = useRef<HTMLButtonElement>(null);
  const { closing, dismiss } = useBetaPopupDismiss(onClose);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    getOwnerHoneypotRecords(ip)
      .then((result) => {
        if (!cancelled) setPayload(result);
      })
      .catch((cause) => {
        if (!cancelled) setError(cause instanceof Error ? cause.message : t("honeypot.recordFailed"));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [ip, t]);

  useEffect(() => {
    closeRef.current?.focus({ preventScroll: true });
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        dismiss();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [dismiss]);

  const records = payload?.records ?? [];

  return (
    <div className={`modal-backdrop${closing ? " is-closing" : ""}`} role="presentation" onClick={dismiss}>
      <section
        className={`modal-card honeypot-records-dialog${closing ? " is-closing" : ""}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby="honeypot-records-title"
        onClick={(event) => event.stopPropagation()}
      >
        <header className="honeypot-records-head">
          <div>
            <span className="beta-popup-media" aria-hidden="true"><Icon name="shield" size={22} /></span>
            <span className="panel-kicker">{t("honeypot.recordDialogKicker")}</span>
            <h3 id="honeypot-records-title">{t("honeypot.recordDialogTitle", { ip })}</h3>
            <p>{t("honeypot.recordDialogBody")}</p>
          </div>
          <button ref={closeRef} type="button" className="button button-muted button-small" onClick={dismiss}>
            {t("honeypot.close")}
          </button>
        </header>

        {loading ? (
          <p className="honeypot-records-note">{t("honeypot.recordLoading")}</p>
        ) : error ? (
          <p className="honeypot-records-note is-error" role="alert">{error}</p>
        ) : records.length === 0 ? (
          <p className="honeypot-records-note">{t("honeypot.recordEmpty")}</p>
        ) : (
          <>
            <p className="honeypot-records-note">
              {t("honeypot.recordCount", { count: formatNumber(payload?.total ?? records.length) })}
              {payload?.truncated
                ? ` · ${t("honeypot.recordTruncated", { count: formatNumber(records.length) })}`
                : ""}
            </p>
            <ol className="honeypot-record-list">
              {records.map((record, index) => {
                const headers = Object.entries(record.headers ?? {});
                return (
                  <li className="honeypot-record" key={`${record.at}-${index}`}>
                    <div className="honeypot-record-line">
                      <time dateTime={new Date(record.at * 1000).toISOString()}>
                        {new Date(record.at * 1000).toLocaleString()}
                      </time>
                      <span
                        className={`honeypot-record-status${record.status >= 500 ? " is-danger" : record.status >= 400 ? " is-warn" : " is-ok"}`}
                        aria-label={t("honeypot.recordStatus", { status: record.status })}
                      >
                        {record.status}
                      </span>
                      <code>{record.method} {record.path}{record.query ? `?${record.query}` : ""}</code>
                    </div>
                    <div className="honeypot-record-meta">
                      <span>{record.host || t("honeypot.unknownHost")}</span>
                      {record.type && <span>{record.type}</span>}
                      {typeof record.duration_ms === "number" && (
                        <span>{t("honeypot.recordDuration", { ms: record.duration_ms })}</span>
                      )}
                    </div>
                    {record.user_agent && <code className="honeypot-record-agent">{record.user_agent}</code>}
                    {headers.length > 0 && (
                      <AnimatedDetails className="honeypot-hit-agent">
                        <summary>
                          {t("honeypot.recordHeaders", { count: headers.length })}
                          <Icon name="chevron" className="honeypot-caret" />
                        </summary>
                        <dl className="honeypot-record-headers">
                          {headers.map(([name, value]) => (
                            <div key={name}>
                              <dt>{name}</dt>
                              <dd>{value}</dd>
                            </div>
                          ))}
                        </dl>
                      </AnimatedDetails>
                    )}
                  </li>
                );
              })}
            </ol>
          </>
        )}
      </section>
    </div>
  );
}
