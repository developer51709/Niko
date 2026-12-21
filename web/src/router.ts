export type Page = "home" | "commands" | "docs" | "docs-detail" | "developers" | "status" | "leaderboard" | "guild-leaderboard" | "dashboard" | "developer" | "partner-landing" | "partner-portal" | "staff" | "staff-email" | "staff-email-reports" | "email-report" | "appeal" | "application" | "team-application" | "team" | "team-member" | "support" | "discord" | "partnership" | "privacy" | "terms" | "data-removal" | "community" | "donate" | "billing" | "gift" | "gift-claim" | "transcript" | "changelog" | "changelog-detail" | "flagged-media" | "not-found" | "render-lab";

// Unlisted scratch route for eyeballing Discord text and profile popup
// rendering. It is deliberately not linked, documented, or prerendered.
export const RENDER_LAB_PATH = "/render-lab-b7f3e91c";
export type DashSection = "overview" | "leveling" | "moderation" | "server" | "onboarding" | "tickets" | "notifications" | "boosters" | "applications" | "ai" | "customization" | "economy" | "backups";
export type UserTab = "overview" | "economy" | "achievements" | "backups";
export type DashboardView = "overview" | "servers" | "guild";

const USER_TABS: UserTab[] = ["overview", "economy", "achievements", "backups"];

declare global {
  interface Window {
    /**
     * What the server told the page when it served it (see
     * `social.render_site_shell`): the build it came from, and — on a section
     * subdomain — the apex path this host serves from its own root, "/dashboard"
     * on `dash.example.com`, where `/staff` is `/dashboard/staff`. Absent on the
     * apex, where paths already are what they say.
     */
    __NIKO_SHELL__?: {
      build?: string;
      prefix?: string;
      unknown?: boolean;
      /** The API host: it serves the developer API and no website pages. */
      api?: boolean;
      site?: string;
      /** Apex section path → the origin that serves it (`/dashboard` →
       *  `https://dash.example.com`), present when subdomain routing is on. */
      sections?: Record<string, string>;
    };
  }
}

const SHELL = (typeof window === "undefined" ? undefined : window.__NIKO_SHELL__) || {};
const PATH_PREFIX = SHELL.prefix || "";

/** The apex path this host serves its root from; empty on the apex itself. */
export function pathPrefix() {
  return PATH_PREFIX;
}

/**
 * The build this page was served from; "" when the server could not name one
 * (a checkout without a bundle on disk). An open tab compares it with what the
 * site answers later to know whether it is running stale code.
 */
export function siteBuild() {
  return SHELL.build || "";
}

/**
 * True when the server answered this request because the host serves no site
 * (an unused subdomain of the site's own domain). The page is the subdomain
 * variant of the 404, whatever the path asks for.
 */
export function unknownHost() {
  return SHELL.unknown === true;
}

/**
 * True when the server answered because this host serves the developer API.
 * The host has no website pages, so every path is that host's own page
 * (`ApiHostPage`), whatever it asks for.
 */
export function apiHost() {
  return SHELL.api === true;
}

/** The site's own origin, set when the page was served from another host. */
export function siteOrigin() {
  return SHELL.site || "";
}

/** The origin that serves an apex section, or "" when it lives on this host. */
export function sectionOrigin(path: string) {
  const origin = (SHELL.sections || {})[path] || "";
  // This host already is that section (or the site does not route sections onto
  // their own hosts), so the path stays where it is.
  return PATH_PREFIX ? "" : origin;
}

/**
 * Where the dashboard lives, as something to hand to the browser: the short
 * form on its own subdomain when the site routes sections that way, and this
 * host's own ``/dashboard`` path otherwise. An absolute result is a real
 * navigation — the dashboard is a different origin then, not a page to push.
 */
export function dashboardHref() {
  const origin = sectionOrigin("/dashboard");
  if (origin) return `${origin}/dashboard`;
  // On the dash host the dashboard root is the site root, which the path prefix
  // already accounts for.
  if (PATH_PREFIX === "/dashboard") return publicPath("/dashboard");
  // On any other section host (the status page) the dashboard belongs to the
  // site, so the link leaves this host instead of asking it for a page it does
  // not serve.
  if (PATH_PREFIX) return siteHref("/dashboard");
  return "/dashboard";
}

/**
 * Where the gift site lives: the gift subdomain when section routing is on,
 * otherwise the `/gift` page on this host. `path` is relative to the gift site
 * root (`/` or `/claim/<id>`).
 */
export function giftHref(path = "/") {
  const suffix = path === "/" ? "/" : path;
  const origin = sectionOrigin("/gift");
  if (origin) return `${origin}${suffix}`;
  const apex = path === "/" ? "/gift" : `/gift${path}`;
  if (PATH_PREFIX === "/gift") return publicPath(apex);
  if (PATH_PREFIX) return siteHref(apex);
  return apex;
}

/** The apex path behind a URL on this host: "/staff" -> "/dashboard/staff". */
export function apexPath(pathname: string) {
  if (!PATH_PREFIX) return pathname;
  if (pathname === "/") return PATH_PREFIX;
  if (pathname === PATH_PREFIX || pathname.startsWith(`${PATH_PREFIX}/`)) return pathname;
  return `${PATH_PREFIX}${pathname}`;
}

/** What this host's address bar shows for an apex path: "/dashboard/staff" -> "/staff". */
export function publicPath(path: string) {
  if (!PATH_PREFIX) return path;
  if (path === PATH_PREFIX) return "/";
  if (path.startsWith(`${PATH_PREFIX}/`)) return path.slice(PATH_PREFIX.length);
  return path;
}

/** The current page in the apex form, whichever host this is. */
export function currentPath() {
  return apexPath(window.location.pathname);
}

/**
 * The host of the site itself: a section host minus its label.
 * `dash.nikobot.cc` -> `nikobot.cc`, port and all.
 */
function apexHost() {
  return window.location.host.replace(/^[^.]+\./, "");
}

/**
 * A URL to hand to the browser for an apex path. On the apex it is the path
 * itself; on a section host it is the path where it really lives — the short
 * form for the host's own subtree, the site's own origin for everything else.
 */
export function siteHref(path: string) {
  if (!PATH_PREFIX || !path.startsWith("/")) return path;
  if (path === PATH_PREFIX || path.startsWith(`${PATH_PREFIX}/`)) return publicPath(path);
  return `${window.location.protocol}//${apexHost()}${path}`;
}

function normalizedPath(pathname: string) {
  return pathname.replace(/\/+$/, "") || "/";
}

export function pageFromPath(pathname = currentPath()): Page {
  const path = normalizedPath(pathname);
  if (path === RENDER_LAB_PATH) return "render-lab";
  if (path === "/appeals/blacklist") return "appeal";
  if (path === "/commands") return "commands";
  if (path === "/status") return "status";
  if (path === "/leaderboard") return "leaderboard";
  if (path.startsWith("/levels/")) return "guild-leaderboard";
  if (path === "/docs") return "docs";
  if (path.startsWith("/docs/")) return "docs-detail";
  if (path === "/developers" || path.startsWith("/developers/")) return "developers";
  if (path === "/dashboard/developer" || path.startsWith("/dashboard/developer/")) return "developer";
  // Hidden partner portal for invited partner owners, the owner, and Head Admins.
  if (path === "/dashboard/partner" || path.startsWith("/dashboard/partner/")) return "partner-portal";
  if (path === "/dashboard/staff") return "staff";
  // The hidden staff mailbox sits beside the workspace, never under its hash
  // tabs, so it is its own page.
  if (path === "/dashboard/staff/email/reports") return "staff-email-reports";
  if (path === "/dashboard/staff/email") return "staff-email";
  // The public form behind the "report this message" link in a sent mail. It is
  // reached from an inbox, never from this site, so nothing links here.
  if (path.startsWith("/report/") && path.split("/").filter(Boolean).length >= 2) return "email-report";
  if (path === "/team/apply" || path.startsWith("/team/apply/")) return "team-application";
  if (path.startsWith("/apply/")) return "application";
  if (path === "/dashboard" || path.startsWith("/dashboard/")) return "dashboard";
  if (path === "/team") return "team";
  if (path === "/support") return "support";
  // The page a flagged-image placeholder in a log entry links to. Its `?type=`
  // names which content filter fired; the page reads it itself.
  if (path === "/help/flagged-media") return "flagged-media";
  if (path === "/discord/partnership") return "partnership";
  if (path.startsWith("/partner/") && path.split("/").filter(Boolean).length === 2) return "partner-landing";
  if (path === "/partner") return "partnership";
  if (path === "/discord") return "discord";
  if (path.startsWith("/team/")) return "team-member";
  if (path === "/privacy") return "privacy";
  if (path === "/terms") return "terms";
  if (path === "/data-removal") return "data-removal";
  if (path === "/community") return "community";
  if (path === "/donate" || path.startsWith("/donate")) return "donate";
  if (path.startsWith("/gift/claim/")) return "gift-claim";
  if (path === "/gift" || path === "/billing/gift") return "gift";
  if (path.startsWith("/gift/")) return "not-found";
  if (path === "/billing" || path.startsWith("/billing/")) return "billing";
  if (path === "/transcript" || path.startsWith("/transcript/")) return "transcript";
  if (path === "/changelog") return "changelog";
  if (path.startsWith("/changelog/")) return "changelog-detail";
  // Only the root is the home page. Everything else that matched nothing is a
  // page the site does not have, and saying so is better than showing the home
  // page under a URL that will keep looking broken.
  return path === "/" ? "home" : "not-found";
}

export function dashboardPath(guildId?: string, section: DashSection = "overview") {
  return guildId ? `/dashboard/${guildId}/${section}` : "/dashboard";
}

/** Personal tabs live under `/dashboard` and never select a server. */
export function dashboardUserPath(tab: UserTab = "overview") {
  return tab === "overview" ? "/dashboard" : `/dashboard/me/${tab}`;
}

/** The developer portal's tabs, each with its own address under the portal. */
export type DeveloperTab = "overview" | "applications" | "keys" | "logs" | "review" | "access";

const DEVELOPER_TABS: DeveloperTab[] = ["overview", "applications", "keys", "logs", "review", "access"];

/** Which developer portal tab an address names; the portal root is the overview. */
export function developerTabFromPath(pathname = currentPath()): DeveloperTab {
  const parts = normalizedPath(pathname).split("/").filter(Boolean);
  if (parts[0] !== "dashboard" || parts[1] !== "developer") return "overview";
  const tab = parts[2] as DeveloperTab | undefined;
  return tab && DEVELOPER_TABS.includes(tab) ? tab : "overview";
}

/** The address a developer portal tab lives at, in the apex form. */
export function developerPortalPath(tab: DeveloperTab = "overview") {
  return tab === "overview" ? "/dashboard/developer" : `/dashboard/developer/${tab}`;
}

/** The pages of one registered application: what its own sidebar lists. */
export type DeveloperApplicationPage = "overview" | "settings" | "analytics" | "logs";

const DEVELOPER_APPLICATION_PAGES: DeveloperApplicationPage[] = ["overview", "settings", "analytics", "logs"];

/**
 * The application an address names and the page of it, read from
 * `/dashboard/developer/applications/<id>[/<page>]`. The applications list
 * itself (no id) is the portal's own Applications tab, not an application.
 */
export function developerApplicationRoute(pathname = currentPath()): {
  id: string | null;
  page: DeveloperApplicationPage;
} {
  const parts = normalizedPath(pathname).split("/").filter(Boolean);
  if (parts[0] !== "dashboard" || parts[1] !== "developer" || parts[2] !== "applications") {
    return { id: null, page: "overview" };
  }
  const id = parts[3] || null;
  const page = parts[4] as DeveloperApplicationPage | undefined;
  return { id, page: page && DEVELOPER_APPLICATION_PAGES.includes(page) ? page : "overview" };
}

/** The address of one page of a registered application, in the apex form. */
export function developerApplicationPath(id: string, page: DeveloperApplicationPage = "overview") {
  const base = `/dashboard/developer/applications/${encodeURIComponent(id)}`;
  return page === "overview" ? base : `${base}/${page}`;
}

export function dashboardServersPath() {
  return "/dashboard/servers";
}

/** The hidden partner portal page. Never linked in public navigation. */
export function partnerPortalPath() {
  return "/dashboard/partner";
}

/** The partner landing slug from the current path, or empty. */
export function partnerSlugFromPath(pathname = currentPath()) {
  const parts = normalizedPath(pathname).split("/").filter(Boolean);
  return parts[0] === "partner" && parts[1] ? parts[1] : "";
}

/** The bot owner's queue for reports filed from the footer of a sent mail. */
export function staffEmailReportsPath() {
  return "/dashboard/staff/email/reports";
}

export function dashboardRoute(): { view: DashboardView; guildId: string | null; section: DashSection; tab: UserTab } {
  const parts = normalizedPath(currentPath()).split("/").filter(Boolean);
  const known: DashSection[] = ["overview", "leveling", "moderation", "server", "onboarding", "tickets", "notifications", "boosters", "applications", "ai", "customization", "economy", "backups"];
  if (parts[1] === "servers") {
    return { view: "servers", guildId: null, section: "overview", tab: "overview" };
  }
  if (!parts[1] || parts[1] === "staff") {
    return { view: "overview", guildId: null, section: "overview", tab: "overview" };
  }
  if (parts[1] === "me") {
    return {
      view: "overview",
      guildId: null,
      section: "overview",
      tab: USER_TABS.includes(parts[2] as UserTab) ? parts[2] as UserTab : "overview",
    };
  }
  return {
    view: "guild",
    guildId: parts[1] || null,
    section: known.includes(parts[2] as DashSection) ? parts[2] as DashSection : "overview",
    tab: "overview",
  };
}

export function navigate(path: string) {
  if (!path.startsWith("/")) return;
  // A section host only serves its own subtree; anything outside it belongs to
  // the site, so it is a real navigation rather than a push into a page this
  // host cannot render.
  if (PATH_PREFIX && path !== PATH_PREFIX && !path.startsWith(`${PATH_PREFIX}/`)) {
    window.location.assign(siteHref(path));
    return;
  }
  // Paths are written in the apex form everywhere; a section host drops the
  // prefix it stands in for, which is what keeps the address bar short.
  window.history.pushState({}, "", publicPath(path));
  window.dispatchEvent(new PopStateEvent("popstate"));
  window.scrollTo({ top: 0, behavior: "smooth" });
}
