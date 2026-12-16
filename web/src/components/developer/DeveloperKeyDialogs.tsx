import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { betaUiEnabled, useBetaAccess } from "../../beta";
import { Icon } from "../Icon";
import { Field } from "../dashboard/FormField";
import { Select } from "../dashboard/Select";
import { DeveloperScopePicker } from "./DeveloperLayout";
import type { DeveloperApplication, DeveloperScope } from "../../types";

/**
 * The small menu at the top right of one API key.
 *
 * A key carries three or four things a developer may do to it, which is too
 * many for a row of buttons on every card. One menu button opens a short list
 * over the page instead, and the list changes with the key's state: an active
 * key is edited, rotated, or revoked; a revoked key can only be deleted.
 */
export type DeveloperKeyMenuItem = {
  id: string;
  label: string;
  icon: string;
  danger?: boolean;
  onSelect: () => void;
};

/** How long the beta menu's closing animation runs before it leaves the page. */
const MENU_EXIT_MS = 170;

export function DeveloperKeyMenu({ label, items }: { label: string; items: DeveloperKeyMenuItem[] }) {
  const beta = betaUiEnabled(useBetaAccess());
  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState<{ left: number; top: number } | null>(null);
  // Only the beta menu animates. It stays on the page while it closes, so the
  // fade can finish before the node is removed.
  const [closing, setClosing] = useState(false);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const exitTimer = useRef<number | null>(null);

  const clearExit = useCallback(() => {
    if (exitTimer.current !== null) {
      window.clearTimeout(exitTimer.current);
      exitTimer.current = null;
    }
  }, []);

  const close = useCallback((restoreFocus = false) => {
    if (restoreFocus) buttonRef.current?.focus({ preventScroll: true });
    if (!beta || !open) {
      setOpen(false);
      setPosition(null);
      setClosing(false);
      return;
    }
    setClosing(true);
    clearExit();
    const reduced = typeof window !== "undefined"
      && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    exitTimer.current = window.setTimeout(() => {
      setOpen(false);
      setPosition(null);
      setClosing(false);
      exitTimer.current = null;
    }, reduced ? 0 : MENU_EXIT_MS);
  }, [beta, open, clearExit]);

  useEffect(() => clearExit, [clearExit]);

  const toggle = () => {
    if (open) {
      close();
      return;
    }
    clearExit();
    setClosing(false);
    const rect = buttonRef.current?.getBoundingClientRect();
    if (!rect) return;
    const width = 180;
    const height = items.length * 36 + 12;
    // Aligned with the button's right edge, flipped upwards when the card is
    // near the bottom of the window.
    const left = Math.max(8, Math.min(window.innerWidth - width - 8, rect.right - width));
    const top = rect.bottom + 6 + height > window.innerHeight - 8
      ? Math.max(8, rect.top - height - 6)
      : rect.bottom + 6;
    setPosition({ left, top });
    setOpen(true);
  };

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: MouseEvent) => {
      const target = event.target as Node;
      if (menuRef.current?.contains(target) || buttonRef.current?.contains(target)) return;
      close();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      close(true);
    };
    const onMove = () => close();
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    window.addEventListener("resize", onMove);
    window.addEventListener("scroll", onMove, true);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("resize", onMove);
      window.removeEventListener("scroll", onMove, true);
    };
  }, [open, close]);

  return (
    <div className="developer-key-menu">
      <button
        ref={buttonRef}
        type="button"
        className="developer-key-menu-button"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={`Actions for ${label}`}
        onClick={toggle}
      >
        <Icon name="more" />
      </button>
      {open && position ? createPortal(
        <div
          ref={menuRef}
          className={`developer-key-menu-popup${beta ? " is-beta" : ""}${closing ? " is-closing" : ""}`}
          role="menu"
          aria-label={`Actions for ${label}`}
          style={{ left: position.left, top: position.top }}
        >
          {items.map((item) => (
            <button
              key={item.id}
              type="button"
              role="menuitem"
              className={`developer-key-menu-item${item.danger ? " is-danger" : ""}`}
              onClick={() => {
                close(true);
                item.onSelect();
              }}
            >
              <Icon name={item.icon} size={14} />
              {item.label}
            </button>
          ))}
        </div>,
        document.body,
      ) : null}
    </div>
  );
}

export type DeveloperKeyFormValues = {
  name: string;
  scopes: string[];
  applicationId: string;
};

/**
 * The create and edit form for one key, in a popup over the page.
 *
 * The same form serves both: creating also picks an application, while editing
 * keeps the key's existing binding. The page opens it and unmounts it, so every
 * open starts from the values it was given.
 */
export function DeveloperKeyDialog({
  mode,
  initialName = "",
  initialScopes = [],
  initialApplicationId = "",
  applications = [],
  scopesForApplication,
  busy = false,
  closing = false,
  onSubmit,
  onClose,
}: {
  mode: "create" | "edit";
  initialName?: string;
  initialScopes?: string[];
  initialApplicationId?: string;
  applications?: DeveloperApplication[];
  scopesForApplication: (applicationId: string) => DeveloperScope[];
  busy?: boolean;
  closing?: boolean;
  onSubmit: (values: DeveloperKeyFormValues) => void;
  onClose: () => void;
}) {
  const [name, setName] = useState(initialName);
  const [scopes, setScopes] = useState<string[]>(initialScopes);
  const [applicationId, setApplicationId] = useState(initialApplicationId);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !busy) {
        event.preventDefault();
        onClose();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [busy, onClose]);

  // A different application offers a different set of permissions, so a scope
  // that no longer applies is dropped when the application changes.
  const available = scopesForApplication(applicationId);
  useEffect(() => {
    const allowed = available.map((scope) => scope.key);
    setScopes((current) => current.filter((scope) => allowed.includes(scope)));
  }, [applicationId, available.map((scope) => scope.key).join(",")]);

  const applicationOptions = applications.map((application) => ({
    value: application.id,
    label: `${application.name} · ${application.bot_user_id}`,
  }));

  const heading = mode === "create" ? "Create an API key" : "Edit API key";

  return createPortal(
    <div
      className={`developer-form-backdrop${closing ? " is-closing" : ""}`}
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !busy) onClose();
      }}
    >
      <section
        className={`developer-form-dialog developer-key-dialog${closing ? " is-closing" : ""}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby="developer-key-dialog-title"
      >
        <header className="developer-form-head">
          <span className="beta-popup-media" aria-hidden="true"><Icon name={mode === "create" ? "plus" : "settings"} size={22} /></span>
          <div>
            <span className="panel-kicker">{mode === "create" ? "New credential" : "Credential settings"}</span>
            <h2 id="developer-key-dialog-title">{heading}</h2>
            <p>
              {mode === "create"
                ? "Name the integration and choose the exact permissions it needs."
                : "Change the name or the permissions. The secret itself does not change."}
            </p>
          </div>
          <button type="button" className="developer-form-close" onClick={onClose} disabled={busy} aria-label="Close key form">
            <Icon name="close" />
          </button>
        </header>

        <div className="form-grid">
          <Field label="Key name" hint="Use a name that identifies the service holding this key.">
            <input
              autoFocus
              value={name}
              maxLength={60}
              placeholder="My leveling bridge"
              onChange={(event) => setName(event.target.value)}
            />
          </Field>
          {mode === "create" ? (
            <Field label="Application" hint="App-bound keys are limited to the application's approved permissions and guilds shared with its bot.">
              <Select options={applicationOptions} value={applicationId} placeholder="Generic key (no application)" onChange={setApplicationId} />
            </Field>
          ) : (
            <Field label="Application" hint="An edit keeps the application this key was created with.">
              <input value={applicationOptions.find((option) => option.value === applicationId)?.label || "Generic key (no application)"} readOnly />
            </Field>
          )}
        </div>

        <Field label="Permissions" hint="Only request the scopes this key actually needs.">
          <DeveloperScopePicker
            scopes={available}
            selected={scopes}
            onToggle={(scope) => setScopes((current) => current.includes(scope) ? current.filter((item) => item !== scope) : [...current, scope])}
          />
        </Field>

        <div className="setting-footer developer-form-footer">
          <span role="status">
            {mode === "create" ? "The secret is shown once, after the key is created." : "Changing the name or scopes takes effect immediately."}
          </span>
          <div className="developer-form-actions">
            <button type="button" className="button button-muted" onClick={onClose} disabled={busy}>Cancel</button>
            <button
              type="button"
              className="button button-primary"
              onClick={() => onSubmit({ name, scopes, applicationId })}
              disabled={busy || !name.trim() || scopes.length === 0}
            >
              {busy ? "Saving…" : mode === "create" ? "Create key" : "Save changes"}
            </button>
          </div>
        </div>
      </section>
    </div>,
    document.body,
  );
}

/**
 * The one-time secret, in the same popup style.
 *
 * A new secret is the only thing on the page a developer must copy before it
 * disappears, so it gets a dialog of its own: a headline saying so, the value,
 * a copy button, and a single way out.
 */
export function DeveloperSecretDialog({
  title,
  name,
  secret,
  closing = false,
  onClose,
}: {
  title: string;
  name: string;
  secret: string;
  closing?: boolean;
  onClose: () => void;
}) {
  const [copied, setCopied] = useState(false);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(secret);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  };

  return createPortal(
    <div
      className={`developer-form-backdrop${closing ? " is-closing" : ""}`}
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <section
        className={`developer-form-dialog developer-key-dialog developer-secret-dialog${closing ? " is-closing" : ""}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby="developer-secret-title"
      >
        <header className="developer-form-head">
          <span className="beta-popup-media" aria-hidden="true"><Icon name="copy" size={22} /></span>
          <div>
            <span className="panel-kicker">Copy this now</span>
            <h2 id="developer-secret-title">{title}</h2>
            <p>The secret for <strong>{name}</strong> is shown once. Store it in a password manager or the environment of the service that will use it.</p>
          </div>
          <button type="button" className="developer-form-close" onClick={onClose} aria-label="Close the secret">
            <Icon name="close" />
          </button>
        </header>
        <div className="developer-secret-value">
          <code>{secret}</code>
          <button type="button" className="button button-small button-primary" onClick={copy}>
            <Icon name="copy" /> {copied ? "Copied" : "Copy"}
          </button>
        </div>
        <div className="setting-footer developer-form-footer">
          <span role="status">{copied ? "Copied to the clipboard." : "This key will not be shown again."}</span>
          <div className="developer-form-actions">
            <button type="button" className="button button-muted" onClick={onClose}>I have stored it</button>
          </div>
        </div>
      </section>
    </div>,
    document.body,
  );
}
