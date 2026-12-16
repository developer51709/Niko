import { useEffect, useLayoutEffect, useRef, useState, type MouseEvent } from "react";
import { createPortal } from "react-dom";
import { betaUiEnabled, useBetaAccess } from "../beta";
import { useStrings } from "../i18n";
import { dashboardHref } from "../router";
import { Icon } from "./Icon";
import { MenuGlyph } from "./MenuGlyph";

interface PublicHeaderActionsProps {
  inviteUrl?: string;
  onNavigate: (path: string) => (event: MouseEvent<HTMLAnchorElement>) => void;
  isDashboard?: boolean;
  menuOpen?: boolean;
  onMenuToggle?: () => void;
}

const publicLinks = [
  { key: "nav.home", path: "/" },
  { key: "nav.commands", path: "/commands" },
  { key: "nav.docs", path: "/docs" },
  { key: "nav.status", path: "/status" },
  { key: "nav.team", path: "/team" },
  { key: "nav.changelog", path: "/changelog" },
];

export function PublicHeaderActions({
  inviteUrl,
  onNavigate,
  isDashboard = false,
  menuOpen = false,
  onMenuToggle,
}: PublicHeaderActionsProps) {
  const { t } = useStrings("shared");
  const triggerRef = useRef<HTMLButtonElement>(null);
  const popoverRef = useRef<HTMLElement>(null);
  const [placement, setPlacement] = useState<{ top: number; right: number } | null>(null);
  // Beta only: the menu stays on the page while it closes, so the fade can run.
  const beta = betaUiEnabled(useBetaAccess());
  const [visible, setVisible] = useState(menuOpen);
  const [closing, setClosing] = useState(false);

  useEffect(() => {
    if (menuOpen) {
      setVisible(true);
      setClosing(false);
      return;
    }
    if (!visible) return;
    if (!beta) {
      setVisible(false);
      return;
    }
    const reduced = typeof window !== "undefined"
      && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    setClosing(true);
    const timer = window.setTimeout(() => {
      setVisible(false);
      setClosing(false);
    }, reduced ? 0 : 180);
    return () => window.clearTimeout(timer);
  }, [menuOpen, visible, beta]);

  // The menu is portalled to <body>: the header carries a backdrop-filter, which
  // turns it into a backdrop root, so a menu nested inside it has only the
  // header's own wash to blur and ends up looking transparent. Out here it frosts
  // the page and the animated backdrop like every other glass panel.
  useLayoutEffect(() => {
    if (!visible) {
      setPlacement(null);
      return;
    }
    const place = () => {
      const trigger = triggerRef.current;
      if (!trigger) return;
      const anchor = trigger.getBoundingClientRect();
      const height = popoverRef.current?.getBoundingClientRect().height ?? 0;
      const gap = 10;
      const pad = 12;
      const top = height
        ? Math.max(pad, Math.min(anchor.bottom + gap, window.innerHeight - pad - height))
        : anchor.bottom + gap;
      setPlacement({ top, right: Math.max(pad, window.innerWidth - anchor.right) });
    };
    place();
    window.addEventListener("scroll", place, true);
    window.addEventListener("resize", place);
    return () => {
      window.removeEventListener("scroll", place, true);
      window.removeEventListener("resize", place);
    };
  }, [visible]);

  // On a site that serves the dashboard from its own subdomain this is an
  // absolute URL to that host; there is then nothing to intercept, and the
  // browser has to make the request.
  const dashboard = dashboardHref();
  const dashboardIsHere = dashboard.startsWith("/");

  if (isDashboard) {
    return (
      <div className="dashboard-menu">
        <button
          ref={triggerRef}
          className="button button-small button-muted dashboard-menu-trigger"
          type="button"
          aria-expanded={menuOpen}
          aria-controls="dashboard-navigation-menu"
          onClick={onMenuToggle}
        >
          {beta ? <MenuGlyph open={menuOpen} /> : <Icon name={menuOpen ? "close" : "menu"} />}
          <span>{t("header.menu")}</span>
        </button>
        {visible && createPortal(
          <nav
            id="dashboard-navigation-menu"
            ref={popoverRef}
            className={`dashboard-menu-popover${beta ? " is-beta" : ""}${closing ? " is-closing" : ""}`}
            aria-label={t("header.dashboardNavigation")}
            style={{
              top: placement?.top ?? 0,
              right: placement?.right ?? 0,
              visibility: placement ? "visible" : "hidden",
            }}
          >
            <span className="dashboard-menu-label">{t("header.navigate")}</span>
            {publicLinks.map((link) => (
              <a key={link.path} href={link.path} onClick={onNavigate(link.path)}>
                {t(link.key)}
              </a>
            ))}
            <a
              className="dashboard-menu-current"
              href={dashboard}
              aria-current="page"
              onClick={dashboardIsHere ? onNavigate("/dashboard") : undefined}
            >
              {t("header.dashboard")}
            </a>
          </nav>,
          document.body,
        )}
      </div>
    );
  }

  return (
    <>
      <a
        className="button button-small button-muted dashboard-link"
        href={dashboard}
        onClick={dashboardIsHere ? onNavigate("/dashboard") : undefined}
      >
        {t("header.dashboard")} <Icon name="arrow" />
      </a>
      <a className="button button-small button-primary public-invite-link" href={inviteUrl || "#"} target="_blank" rel="noreferrer">
        {t("header.add")}
      </a>
      {beta && (
        <div className="dashboard-menu public-mobile-menu">
          <button
            ref={triggerRef}
            className="button button-small button-muted dashboard-menu-trigger"
            type="button"
            aria-expanded={menuOpen}
            aria-controls="public-navigation-menu"
            onClick={onMenuToggle}
          >
            <MenuGlyph open={menuOpen} />
            <span>{t("header.menu")}</span>
          </button>
          {visible && createPortal(
            <nav
              id="public-navigation-menu"
              ref={popoverRef}
              className={`dashboard-menu-popover${beta ? " is-beta" : ""}${closing ? " is-closing" : ""}`}
              aria-label={t("header.mainNavigation")}
              style={{
                top: placement?.top ?? 0,
                right: placement?.right ?? 0,
                visibility: placement ? "visible" : "hidden",
              }}
            >
              <span className="dashboard-menu-label">{t("header.navigate")}</span>
              {publicLinks.map((link) => (
                <a key={link.path} href={link.path} onClick={onNavigate(link.path)}>
                  {t(link.key)}
                </a>
              ))}
            </nav>,
            document.body,
          )}
        </div>
      )}
    </>
  );
}
