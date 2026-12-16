import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { LanguageProvider } from "../i18n";
import { applyAppearance, loadSiteAppearance } from "../appearance";
import "../styles.css";
import "../styles/beta-flat.css";
import "./activity.css";
import { ActivityApp } from "./ActivityApp";

// Paint the default palette before the first render, then refresh it with the
// owner's saved choice once the request answers.
applyAppearance();
void loadSiteAppearance().then((settings) => applyAppearance(settings));

// DiscordMarkdown reads shared strings, so the player needs the same language
// context the site provides around every page.
createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <LanguageProvider>
      <ActivityApp />
    </LanguageProvider>
  </StrictMode>,
);
