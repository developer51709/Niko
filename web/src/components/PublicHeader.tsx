import { useEffect, useRef, useState, type MouseEvent } from "react";
import { betaUiEnabled, useBetaAccess } from "../beta";
import { useBotConfig } from "../hooks/useBotConfig";
import { useStrings } from "../i18n";
import { navigate, sectionOrigin, siteHref, type Page } from "../router";
import { Brand } from "./Brand";
import { Icon } from "./Icon";
import { MenuGlyph } from "./MenuGlyph";
import { PublicHeaderActions } from "./PublicHeaderActions";

// Labels are catalogue keys, not copy: the shared catalogue owns the wording so
// every navigation surface changes language together.
const publicLinks = [
  { key: "nav.home", path: "/", page: "home" as Page },
  { key: "nav.commands", path: "/commands", page: "commands" as Page },
  { key: "nav.docs", path: "/docs", page: "docs" as Page },
  { key: "nav.status", path: "/status", page: "status" as Page },
  { key: "nav.team", path: "/team", page: "team" as Page },
  { key: "nav.changelog", path: "/changelog", page: "changelog" as Page },
];

export function PublicHeader({ page, sidebarOpen = false, onSidebarToggle }: { page: Page; sidebarOpen?: boolean; onSidebarToggle?: () => void }) {
  const config = useBotConfig();
  const { t } = useStrings("shared");
  const isDashboard = page === "dashboard";
  const [menuOpen, setMenuOpen] = useState(false);
  // Beta only: the menu button folds its bars into an X instead of swapping
  // two icons. Everyone else keeps the plain glyph.
  const beta = betaUiEnabled(useBetaAccess());
  const menuRef = useRef<HTMLDivElement>(null);

  // A click anywhere outside the menu (or Escape) closes it, so nobody has to
  // find the Menu button again to dismiss the popover.
  useEffect(() => {
    if (!menuOpen) return;
    const closeOnOutsidePress = (event: PointerEvent) => {
      const target = event.target;
      if (!(target instanceof Node)) return;
      if (menuRef.current?.contains(target)) return;
      // The menus themselves are portalled to <body>, so they live outside this ref.
      if (target instanceof Element && target.closest("#dashboard-navigation-menu, #public-navigation-menu")) return;
      setMenuOpen(false);
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      setMenuOpen(false);
      // Return focus to the trigger so the keyboard position is not lost.
      menuRef.current?.querySelector<HTMLButtonElement>(".dashboard-menu-trigger")?.focus();
    };
    document.addEventListener("pointerdown", closeOnOutsidePress);
    document.addEventListener("keydown", closeOnEscape);
    return () => {
      document.removeEventListener("pointerdown", closeOnOutsidePress);
      document.removeEventListener("keydown", closeOnEscape);
    };
  }, [menuOpen]);

  // The public menu replaces the inline links only below the desktop breakpoint.
  // Close it if the viewport grows past that point while it is open.
  useEffect(() => {
    if (isDashboard) return;
    const desktop = window.matchMedia("(min-width: 1041px)");
    const closeOnDesktop = () => {
      if (desktop.matches) setMenuOpen(false);
    };
    desktop.addEventListener("change", closeOnDesktop);
    return () => desktop.removeEventListener("change", closeOnDesktop);
  }, [isDashboard]);

  const goTo = (path: string) => (event: MouseEvent<HTMLAnchorElement>) => {
    event.preventDefault();
    setMenuOpen(false);
    navigate(path);
  };

  return (
    <header className={`site-header${isDashboard ? " dashboard-header" : ""}`}>
      {isDashboard && onSidebarToggle && (
        <button
          className="dashboard-sidebar-toggle"
          type="button"
          aria-label={t(sidebarOpen ? "header.closeDashboardNav" : "header.openDashboardNav")}
          aria-expanded={sidebarOpen}
          aria-controls="dashboard-sidebar"
          onClick={onSidebarToggle}
        >
          {beta ? <MenuGlyph open={sidebarOpen} /> : <Icon name={sidebarOpen ? "close" : "menu"} />}
        </button>
      )}
      <Brand onNavigate={() => setMenuOpen(false)} />
      {!isDashboard && (
        <nav className="site-nav" aria-label={t("header.mainNavigation")}>
          {publicLinks.map((link) => {
            // A section with a host of its own is linked there, so the visitor
            // lands on its short form instead of the long path it redirects
            // from. ``siteHref`` keeps the rest on this host: on a section
            // host every other page is the site's.
            const remote = sectionOrigin(link.path);
            const current = page === link.page || (link.page === "changelog" && page === "changelog-detail");
            return (
              <a
                key={link.path}
                className={current ? "active" : ""}
                aria-current={current ? "page" : undefined}
                href={remote ? `${remote}/` : siteHref(link.path)}
                onClick={(event) => {
                  event.preventDefault();
                  setMenuOpen(false);
                  if (remote) window.location.assign(`${remote}/`);
                  else navigate(link.path);
                }}
              >
                {t(link.key)}
              </a>
            );
          })}
        </nav>
      )}
      <div className="header-actions" ref={menuRef}>
        <PublicHeaderActions
          inviteUrl={config?.invite_url}
          onNavigate={goTo}
          isDashboard={isDashboard}
          menuOpen={menuOpen}
          onMenuToggle={() => setMenuOpen((open) => !open)}
        />
      </div>
    </header>
  );
}
