import { type FormEvent, useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { X } from "lucide-react";
import { useStrings } from "../../i18n";
import { useBetaPopup } from "../BetaPopup";
import { Icon } from "../Icon";

/**
 * Popup for adding one word or phrase to the blocked-word list.
 *
 * The input starts empty on every open, duplicate words show an inline notice,
 * and Enter submits. Escape, the backdrop, and the close button dismiss it.
 */
export function BlockedWordDialog({
  open,
  words,
  onAdd,
  onClose,
}: {
  open: boolean;
  words: string[];
  onAdd: (word: string) => void;
  onClose: () => void;
}) {
  const { t } = useStrings("dashboard");
  const popup = useBetaPopup(open);
  const headingId = useId();
  const bodyId = useId();
  const fieldId = useId();
  const hintId = useId();
  const inputRef = useRef<HTMLInputElement>(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  const [draft, setDraft] = useState("");
  const normalized = draft.trim().toLowerCase();
  const duplicate = normalized.length > 0 && words.includes(normalized);
  const canSubmit = normalized.length > 0 && !duplicate;

  useEffect(() => {
    if (open) setDraft("");
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const timer = window.setTimeout(() => inputRef.current?.focus({ preventScroll: true }), 0);
    const handle = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        closeRef.current();
      }
    };
    document.addEventListener("keydown", handle);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("keydown", handle);
      if (previous && document.contains(previous)) previous.focus({ preventScroll: true });
    };
  }, [open]);

  const close = () => closeRef.current();
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!canSubmit) return;
    onAdd(normalized);
    close();
  };

  if (!popup.visible) return null;

  return createPortal(
    <div
      className={`blocked-word-backdrop${popup.closing ? " is-closing" : ""}`}
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) close();
      }}
    >
      <section
        className={`blocked-word-dialog${popup.closing ? " is-closing" : ""}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby={headingId}
        aria-describedby={bodyId}
      >
        <header className="blocked-word-dialog-head">
          <span className="blocked-word-dialog-media" aria-hidden="true"><Icon name="shield" size={22} /></span>
          <span className="panel-kicker">{t("moderation.wordsLabel")}</span>
          <h2 id={headingId}>{t("moderation.addWordTitle")}</h2>
          <p id={bodyId}>{t("moderation.addWordBody")}</p>
        </header>
        <button type="button" className="blocked-word-dialog-close" onClick={close} aria-label={t("moderation.closeAddWord")}>
          <X size={17} aria-hidden="true" />
        </button>
        <form className="blocked-word-dialog-form" onSubmit={submit}>
          <div className="form-field blocked-word-dialog-field">
            <label className="form-label" htmlFor={fieldId}>{t("moderation.wordFieldLabel")}</label>
            <input
              ref={inputRef}
              id={fieldId}
              type="text"
              value={draft}
              maxLength={60}
              placeholder={t("moderation.wordPlaceholder")}
              autoComplete="off"
              spellCheck={false}
              aria-invalid={duplicate || undefined}
              aria-describedby={hintId}
              onChange={(event) => setDraft(event.target.value)}
            />
            <small id={hintId} aria-live="polite" className={duplicate ? "blocked-word-dialog-error" : undefined}>
              {duplicate ? t("moderation.wordDuplicate") : t("moderation.wordDialogHint")}
            </small>
          </div>
          <footer className="blocked-word-dialog-footer">
            <button type="button" className="button button-muted" onClick={close}>{t("moderation.cancel")}</button>
            <button type="submit" className="button button-primary" disabled={!canSubmit}>{t("moderation.addWord")}</button>
          </footer>
        </form>
      </section>
    </div>,
    document.body,
  );
}
