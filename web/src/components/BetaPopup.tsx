import { useCallback, useEffect, useRef, useState } from "react";
import { betaUiEnabled, useBetaAccess } from "../beta";

/** How long the closing animation runs before a popup leaves the page. */
export const POPUP_EXIT_MS = 300;

function reducedMotion() {
  return typeof window !== "undefined"
    && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

/**
 * Keeps a beta popup on the page while its closing animation runs.
 *
 * Without beta the popup opens and closes at once, as it always did. With beta
 * it stays mounted for one closing beat with `closing` set, so the stylesheet
 * can play the same blur-and-turn exit as the beta confirmation prompt.
 */
export function useBetaPopup(open: boolean, exitMs = POPUP_EXIT_MS) {
  const beta = betaUiEnabled(useBetaAccess());
  const [mounted, setMounted] = useState(open);

  useEffect(() => {
    if (open) {
      setMounted(true);
      return;
    }
    if (!mounted) return;
    if (!beta) {
      setMounted(false);
      return;
    }
    const timer = window.setTimeout(() => setMounted(false), reducedMotion() ? 0 : exitMs);
    return () => window.clearTimeout(timer);
  }, [open, mounted, beta, exitMs]);

  const visible = beta ? open || mounted : open;
  const closing = beta && mounted && !open;
  return { beta, visible, closing };
}

/**
 * The same presence rule for a popup opened from a nullable value.
 *
 * It returns the last value while the closing animation runs, so the dialog
 * still has its data to draw until it leaves the page.
 */
export function useBetaPopupValue<T>(value: T | null | undefined, exitMs = POPUP_EXIT_MS) {
  const open = value !== null && value !== undefined;
  const presence = useBetaPopup(open, exitMs);
  const [last, setLast] = useState<T | null | undefined>(value);

  useEffect(() => {
    if (open) setLast(value);
  }, [open, value]);

  const shown = presence.visible ? (open ? value : last) : null;
  return { ...presence, value: shown as T | null | undefined };
}

/**
 * For a popup that is mounted only while it is open: delays `onClose` for the
 * length of the closing animation and reports `closing` meanwhile.
 */
export function useBetaPopupDismiss(onClose: () => void, exitMs = POPUP_EXIT_MS) {
  const beta = betaUiEnabled(useBetaAccess());
  const [closing, setClosing] = useState(false);
  const timer = useRef<number | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => () => {
    if (timer.current !== null) window.clearTimeout(timer.current);
  }, []);

  const dismiss = useCallback(() => {
    if (closing) return;
    if (!beta) {
      onCloseRef.current();
      return;
    }
    setClosing(true);
    timer.current = window.setTimeout(() => {
      timer.current = null;
      onCloseRef.current();
    }, reducedMotion() ? 0 : exitMs);
  }, [beta, closing, exitMs]);

  return { beta, closing, dismiss };
}
