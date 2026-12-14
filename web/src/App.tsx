import { useEffect, useState } from "react";
import { CommandsPage } from "./pages/CommandsPage";
import { DashboardPage } from "./pages/DashboardPage";
import { DeveloperPortalPage } from "./pages/DeveloperPortalPage";
import { DeveloperDocsPage } from "./pages/DeveloperDocsPage";
import { DocsPage, DocsSlugPage } from "./pages/DocsPage";
import { LeaderboardPage } from "./pages/LeaderboardPage";
import { StatusPage } from "./pages/StatusPage";
import { GuildLeaderboardPage } from "./pages/GuildLeaderboardPage";
import { HomePage } from "./pages/HomePage";
import { DonatePage } from "./pages/DonatePage";
import { BillingPage } from "./pages/BillingPage";
import { GiftPremiumPage } from "./pages/GiftPremiumPage";
import { LegalPage } from "./pages/LegalPage";
import { DataRemovalPage } from "./pages/DataRemovalPage";
import { TranscriptPage } from "./pages/TranscriptPage";
import { ChangelogPage } from "./pages/ChangelogPage";
import { ChangelogSlugPage } from "./pages/ChangelogSlugPage";
import { TeamPage, TeamMemberPage } from "./pages/TeamPage";
import { RenderLabPage } from "./pages/RenderLabPage";
import { NotFoundPage } from "./pages/NotFoundPage";
import { ApiHostPage } from "./pages/ApiHostPage";
import { StaffDashboardPage } from "./pages/StaffDashboardPage";
import { StaffEmailPage } from "./pages/StaffEmailPage";
import { StaffEmailReportsPage } from "./pages/StaffEmailReportsPage";
import { EmailReportPage } from "./pages/EmailReportPage";
import { BlacklistAppealPage } from "./pages/BlacklistAppealPage";
import { StaffApplicationPage } from "./pages/StaffApplicationPage";
import { TeamStaffApplicationPage } from "./pages/TeamStaffApplicationPage";
import { DiscordRedirectPage, SupportPage } from "./pages/SupportPage";
import { FlaggedMediaPage } from "./pages/FlaggedMediaPage";
import { PartnershipPage } from "./pages/PartnershipPage";
import { ContextMenuHost } from "./components/ContextMenu";
import { ToastHost } from "./components/ToastHost";
import { UpdatePrompt } from "./components/UpdatePrompt";
import { OwnerDevtools } from "./components/OwnerDevtools";
import { ShaderBackground } from "./components/ShaderBackground";
import { apiHost, currentPath, pageFromPath, unknownHost, type Page } from "./router";
import { usePageTitle } from "./i18n";
import { useBetaDocumentFlag } from "./beta";
import { applyAppearance, clearAppearance, loadSiteAppearance } from "./appearance";

export function App() {
  const [page, setPage] = useState<Page>(pageFromPath);
  // One flag on the root element turns on every beta transition below, so a
  // page never has to pass it down to its panels and menus.
  const beta = useBetaDocumentFlag();
  // The owner's palette is for the beta interface only: it is fetched once per
  // beta visit and written onto the root, and a visitor without beta gets the
  // shipped colours back.
  useEffect(() => {
    if (!beta) {
      clearAppearance();
      return;
    }
    let cancelled = false;
    void loadSiteAppearance().then((settings) => {
      if (!cancelled) applyAppearance(settings);
    });
    return () => {
      cancelled = true;
    };
  }, [beta]);
  // Client-side navigation never asks the server for a new document, so the tab
  // title is re-stamped here from the page's catalogue in the chosen language.
  // The API host is the exception: it serves no page of the site, and its head
  // carries the title it should keep.
  usePageTitle(page, !apiHost());
  useEffect(() => {
    const handle = () => setPage(pageFromPath());
    window.addEventListener("popstate", handle);
    return () => window.removeEventListener("popstate", handle);
  }, []);

  let pageContent;
  // The API host serves the developer API and no pages, so it shows what it
  // does serve instead of rendering the site page the path happens to name.
  if (apiHost()) pageContent = <ApiHostPage />;
  // A host that serves no site is a 404 whatever the path says; the server
  // already answered with a 404 status and said so in the shell state.
  else if (unknownHost()) pageContent = <NotFoundPage variant="subdomain" />;
  else if (page === "commands") pageContent = <CommandsPage />;
  else if (page === "status") pageContent = <StatusPage />;
  else if (page === "leaderboard") pageContent = <LeaderboardPage />;
  else if (page === "guild-leaderboard") {
    // Read through the router: on a section subdomain the address bar is short
    // and the apex path behind it is what the page params are cut from.
    const pathParts = currentPath().split("/").filter(Boolean);
    pageContent = <GuildLeaderboardPage guildId={pathParts[1] || ""} />;
  }
  else if (page === "docs-detail") {
    const pathParts = currentPath().split("/").filter(Boolean);
    pageContent = <DocsSlugPage slug={pathParts[pathParts.length - 1] || ""} />;
  }  else if (page === "docs") pageContent = <DocsPage />;
  else if (page === "developers") pageContent = <DeveloperDocsPage />;
  else if (page === "developer") pageContent = <DeveloperPortalPage />;
  else if (page === "staff") pageContent = <StaffDashboardPage />;
  else if (page === "staff-email") pageContent = <StaffEmailPage />;
  else if (page === "staff-email-reports") pageContent = <StaffEmailReportsPage />;
  else if (page === "email-report") pageContent = <EmailReportPage />;
  else if (page === "appeal") pageContent = <BlacklistAppealPage />;
  else if (page === "application") pageContent = <StaffApplicationPage />;
  else if (page === "team-application") pageContent = <TeamStaffApplicationPage />;
  else if (page === "dashboard") pageContent = <DashboardPage />;
  else if (page === "team") pageContent = <TeamPage />;
  else if (page === "team-member") pageContent = <TeamMemberPage profileKey={currentPath().split("/").filter(Boolean)[1] || ""} />;
  else if (page === "support") pageContent = <SupportPage />;
  else if (page === "flagged-media") pageContent = <FlaggedMediaPage />;
  else if (page === "discord") pageContent = <DiscordRedirectPage />;
  else if (page === "partnership") pageContent = <PartnershipPage />;
  else if (page === "privacy") pageContent = <LegalPage type="privacy" />;
  else if (page === "terms") pageContent = <LegalPage type="terms" />;
  else if (page === "data-removal") pageContent = <DataRemovalPage />;
  else if (page === "community") pageContent = <LegalPage type="community" />;
  else if (page === "donate") pageContent = <DonatePage />;
  else if (page === "billing") pageContent = <BillingPage />;
  else if (page === "gift") pageContent = <GiftPremiumPage />;
  else if (page === "transcript") {
    const pathParts = currentPath().split("/").filter(Boolean);
    pageContent = <TranscriptPage transcriptId={pathParts[1] || ""} />;
  } else if (page === "render-lab") pageContent = <RenderLabPage />;
  else if (page === "changelog") pageContent = <ChangelogPage />;
  else if (page === "changelog-detail") {
    const pathParts = currentPath().split("/").filter(Boolean);
    pageContent = <ChangelogSlugPage slug={pathParts[pathParts.length - 1] || ""} />;
  } else if (page === "not-found") pageContent = <NotFoundPage variant="page" />;
  else pageContent = <HomePage />;

  return (
    <>
      {/* Beta keeps one solid colour behind the page, so the animated shader
          is not rendered at all — a stopped animation still costs a frame. */}
      {!beta && (
        <div className="site-ambient" aria-hidden="true">
          <ShaderBackground className="ambient-effect-canvas" />
        </div>
      )}
      <div className="site-content">{pageContent}</div>
      <ContextMenuHost />
      <ToastHost />
      <UpdatePrompt />
      <OwnerDevtools />
    </>
  );
}
