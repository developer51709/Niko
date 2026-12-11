import { useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Icon } from "../Icon";

/** How long the closing animation runs before the popup leaves the page. */
const EXIT_MS = 300;

/**
 * The beta confirmation prompt.
 *
 * Same question and the same two answers as the standard prompt, in the layout
 * the beta interface is trying out: an icon tile above a centred headline, the
 * explanation under it, and a tinted footer holding the buttons. The popup
 * rises from behind the page with a short blur and turn, unless the visitor
 * asked their device for less motion, in which case it simply fades.
 *
 * It keeps the behaviour a destructive question needs: Escape and the backdrop
 * cancel, the safe button takes focus, and the destructive one fires only on an
 * explicit click or Enter on itself.
 */
export type BetaConfirmDialogProps = {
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

export function BetaConfirmDialog({
  open,
  title,
  body,
  confirmLabel,
  cancelLabel,
  danger = false,
  busy = false,
  onConfirm,
  onCancel,
}: BetaConfirmDialogProps) {
  const headingId = useId();
  const bodyId = useId();
  const cancelRef = useRef<HTMLButtonElement>(null);
  // The popup stays on the page for the length of its closing animation. It
  // unrolls the entrance: a blur, a fade and the same turn, played backwards.
  const [mounted, setMounted] = useState(open);
  const [closing, setClosing] = useState(false);

  useEffect(() => {
    if (open) {
      setMounted(true);
      setClosing(false);
      return;
    }
    if (!mounted) return;
    const reduced = typeof window !== "undefined"
      && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    setClosing(true);
    const timer = window.setTimeout(() => {
      setMounted(false);
      setClosing(false);
    }, reduced ? 0 : EXIT_MS);
    return () => window.clearTimeout(timer);
  }, [open, mounted]);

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

  if (!mounted) return null;

  return createPortal(
    <div
      className={`beta-confirm-backdrop${closing ? " is-closing" : ""}`}
      onMouseDown={(event) => {
        // Only a click that starts and ends on the backdrop dismisses: a drag
        // out of the card must not cancel it.
        if (event.target === event.currentTarget && !busy) onCancel();
      }}
    >
      <div
        className={`beta-confirm${danger ? " is-danger" : ""}${closing ? " is-closing" : ""}`}
        role="alertdialog"
        aria-modal="true"
        aria-labelledby={headingId}
        aria-describedby={bodyId}
      >
        <header className="beta-confirm-header">
          <span className="beta-confirm-media" aria-hidden="true">
            <Icon name={danger ? "alert" : "check"} size={22} />
          </span>
          <h2 id={headingId} className="beta-confirm-title">{title}</h2>
          <p id={bodyId} className="beta-confirm-text">{body}</p>
        </header>
        <footer className="beta-confirm-footer">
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
