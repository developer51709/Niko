import { useEffect, useId, useRef } from "react";
import { createPortal } from "react-dom";
import { Icon } from "../Icon";
import { useBetaPopup } from "../BetaPopup";

type Props = {
  open: boolean;
  title: string;
  /** What the action does, in the space of a sentence or two. */
  body: string;
  confirmLabel: string;
  cancelLabel: string;
  /** A destructive action paints its button and its icon red. */
  danger?: boolean;
  /** The action is running, so neither button may fire again. */
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
};

/**
 * The dashboard's own confirmation prompt.
 *
 * An icon tile above a centred headline, the explanation under it, and a
 * tinted footer holding the buttons. The popup rises from behind the page with
 * a short blur and turn, unless the visitor asked their device for less
 * motion, in which case it simply fades.
 *
 * It keeps the behaviour a destructive question needs: Escape and the backdrop
 * cancel, the safe button takes focus, and the destructive one fires only on an
 * explicit click or Enter on itself.
 */
export function ConfirmDialog({
  open,
  title,
  body,
  confirmLabel,
  cancelLabel,
  danger = false,
  busy = false,
  onConfirm,
  onCancel,
}: Props) {
  const headingId = useId();
  const bodyId = useId();
  const cancelRef = useRef<HTMLButtonElement>(null);
  const { visible, closing } = useBetaPopup(open);

  useEffect(() => {
    if (!open) return;
    const handle = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        if (!busy) onCancel();
      }
    };
    document.addEventListener("keydown", handle);
    cancelRef.current?.focus({ preventScroll: true });
    return () => document.removeEventListener("keydown", handle);
  }, [open, busy, onCancel]);

  if (!visible) return null;

  return createPortal(
    <div
      className={`confirm-dialog-backdrop${closing ? " is-closing" : ""}`}
      onMouseDown={(event) => {
        // Only a click that starts and ends on the backdrop dismisses: a drag
        // out of the card must not cancel it.
        if (event.target === event.currentTarget && !busy) onCancel();
      }}
    >
      <div
        className={`confirm-dialog${danger ? " is-danger" : ""}${closing ? " is-closing" : ""}`}
        role="alertdialog"
        aria-modal="true"
        aria-labelledby={headingId}
        aria-describedby={bodyId}
      >
        <header className="confirm-dialog-header">
          <span className="confirm-dialog-media" aria-hidden="true">
            <Icon name={danger ? "alert" : "check"} size={22} />
          </span>
          <h2 id={headingId} className="confirm-dialog-title">{title}</h2>
          <p id={bodyId} className="confirm-dialog-text">{body}</p>
        </header>
        <footer className="confirm-dialog-footer">
          <button
            ref={cancelRef}
            type="button"
            className="button button-muted"
            onClick={onCancel}
            disabled={busy}
          >
            {cancelLabel}
          </button>
          <button
            type="button"
            className={`button ${danger ? "button-danger" : "button-primary"}`}
            onClick={onConfirm}
            disabled={busy}
          >
            {busy ? `${confirmLabel}…` : confirmLabel}
          </button>
        </footer>
      </div>
    </div>,
    document.body,
  );
}
