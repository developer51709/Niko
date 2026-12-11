import { useEffect, useSyncExternalStore } from "react";
import type { BetaAccess } from "./types";

/**
 * Beta access, kept in one small store.
 *
 * The flag arrives on `/auth/status`, which every dashboard page already loads,
 * so it is written there and read here. A dialog can open from a component that
 * never received the auth object as a prop — the confirmation prompt is one —
 * which is why the flag lives in a store instead of travelling through props.
 *
 * Beta UI needs both halves: the Discord grant and the member's own switch.
 */
const NONE: BetaAccess = { granted: false, mode: false };

let state: BetaAccess = NONE;

const listeners = new Set<() => void>();

export function setBetaAccess(next: BetaAccess | undefined | null): void {
  const value = next
    ? { granted: Boolean(next.granted), mode: Boolean(next.mode) }
    : NONE;
  if (value.granted === state.granted && value.mode === state.mode) return;
  state = value;
  for (const listener of listeners) listener();
}

export function getBetaAccess(): BetaAccess {
  return state;
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** The current beta state, re-read whenever `/auth/status` answers again. */
export function useBetaAccess(): BetaAccess {
  return useSyncExternalStore(subscribe, getBetaAccess, getBetaAccess);
}

/** Whether beta-only interface should render for a granted member with it on. */
export function betaUiEnabled(access: BetaAccess = state): boolean {
  return access.granted && access.mode;
}

/**
 * Marks the document while beta interface is on.
 *
 * Transitions that need no component state — a panel fading in, a page rising
 * as it loads — hang off a `data-beta` attribute on the root element, so one
 * flag lights them up for every page instead of a prop threaded through each
 * component. Taking the flag away restores the plain site at once.
 */
export function useBetaDocumentFlag(): boolean {
  const enabled = betaUiEnabled(useBetaAccess());
  useEffect(() => {
    const root = document.documentElement;
    if (enabled) root.dataset.beta = "on";
    else delete root.dataset.beta;
    return () => {
      delete root.dataset.beta;
    };
  }, [enabled]);
  return enabled;
}
