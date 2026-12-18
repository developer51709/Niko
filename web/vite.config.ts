import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import v8 from "node:v8";
import vm from "node:vm";
import { Resvg } from "@resvg/resvg-js";
import * as fontkit from "fontkit";
import sharp from "sharp";
import { parseChangelogEntry, sortChangelog, type ChangelogEntry } from "./src/content/changelog/schema";
import { LEGAL_LAST_UPDATED_ISO } from "./src/content/legal";
import {
  LLMS_COMMANDS,
  LLMS_DOC_GROUPS,
  LLMS_FEATURES,
  LLMS_GETTING_STARTED,
  LLMS_OPTIONAL_LINKS,
  LLMS_OVERVIEW,
  LLMS_SUMMARY,
} from "./src/content/llms";

const SITE_URL = "https://nikobot.cc";
const DOC_CONTENT_DIRECTORY = path.resolve(fileURLToPath(new URL(".", import.meta.url)), "src/content/docs");
const LOCALES_DIRECTORY = path.resolve(fileURLToPath(new URL(".", import.meta.url)), "src/locales");
const CHANGELOG_CONTENT_DIRECTORY = path.resolve(fileURLToPath(new URL(".", import.meta.url)), "src/content/changelog");
const DOC_FRONTMATTER_FIELD = /^([a-z_]+):\s*(.*)$/;
const DEFAULT_DESCRIPTION = "Niko is the warm, capable Discord companion for communities that care.";

// A page the backend renders a social preview, and a Discord component embed,
// for at request time. `landing` marks the pages that also advertise the live
// command, server, and member counts.
// https://docs.discord.com/developers/link-previews/component-embeds
type PageMetadata = { path: string; title: string; description: string; section: string; landing?: boolean };

function escapeHtml(value: string) {
  return value.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/\"/g, "&quot;").replace(/'/g, "&#39;");
}

// The page list the backend renders social previews from. Discord reads the
// component embed out of the served HTML, and rendering it per request is what
// keeps the invite link and the live counts current — so the build only has to
// hand over each page's copy and the card image it uses.
// src/webapp/social_preview.py consumes this file.
function writeSocialPagesManifest(dist: string) {
  const pages = Object.fromEntries(PAGE_METADATA.map((metadata) => {
    const asset = metadata.path === "/" ? "home" : metadata.path.slice(1);
    return [metadata.path, {
      title: metadata.title,
      description: metadata.description,
      section: metadata.section,
      landing: Boolean(metadata.landing),
      image: `${SITE_URL}/og/${asset}.png`,
    }];
  }));
  fs.writeFileSync(
    path.join(dist, "social-pages.json"),
    `${JSON.stringify({ site: SITE_URL, pages }, null, 2)}\n`,
  );
}

function docsMetadata(): PageMetadata[] {
  return fs.readdirSync(DOC_CONTENT_DIRECTORY)
    .filter((file: string) => file.endsWith(".mdx"))
    .map((file: string) => {
      const source = fs.readFileSync(path.join(DOC_CONTENT_DIRECTORY, file), "utf8");
      const frontmatter = source.match(/^---\r?\n([\s\S]*?)\r?\n---\r?\n/);
      if (!frontmatter) throw new Error(`Invalid MDX frontmatter in ${file}`);
      const values = new Map<string, string>();
      for (const line of frontmatter[1].split(/\r?\n/)) {
        const field = line.match(DOC_FRONTMATTER_FIELD);
        if (field) values.set(field[1], field[2]);
      }
      const slug = values.get("slug");
      const title = values.get("title");
      const excerpt = values.get("excerpt");
      if (!slug || !title || !excerpt) throw new Error(`Missing required MDX metadata in ${file}`);
      return {
        path: `/docs/${JSON.parse(slug) as string}`,
        title: `${JSON.parse(title) as string} — Niko docs`,
        description: JSON.parse(excerpt) as string,
        section: "Documentation",
      };
    });
}

function metadataForChangelog(entry: ChangelogEntry): PageMetadata {
  return { path: `/changelog/${entry.slug}`, title: `${entry.title} — Niko changelog`, description: entry.summary, section: entry.version ? `Changelog · v${entry.version}` : "Changelog" };
}

function changelogMarkdown(entry: ChangelogEntry) {
  const lines = [
    `# ${entry.title}`,
    "",
    `- Date: ${entry.date}`,
    ...(entry.version ? [`- Version: ${entry.version}`] : []),
    `- Tags: ${entry.tags.join(", ")}`,
    "",
    entry.summary,
    "",
    "## Highlights",
    ...entry.highlights.flatMap((highlight) => ["", `### ${highlight.title}`, highlight.description]),
    "",
    "## Changes",
    ...entry.changes.flatMap((group) => ["", `### ${group.category}`, ...group.items.map((item) => `- ${item}`)]),
    ...(entry.chart ? ["", "## Chart data", "", "```json", JSON.stringify(entry.chart, null, 2), "```"] : []),
    ...(entry.commits.length ? ["", "## Commits", ...entry.commits.map((commit) => `- ${commit}`)] : []),
  ];
  return `${lines.join("\n")}\n`;
}

type DocEntry = { slug: string; title: string; excerpt: string; category: string; order: number; markdown: string };

// A doc's frontmatter values are JSON strings, which is also how the dashboard
// reads them (``web/src/data/docs.ts``), so an excerpt with quotes or a colon
// stays intact.
function readFrontmatterString(values: Map<string, string>, key: string, file: string) {
  const value = values.get(key);
  if (!value) throw new Error(`Missing ${key} in ${file}`);
  return JSON.parse(value) as string;
}

//: The documents whose copy lives in a per-page locale catalogue. Each one is
//: also written to the build as Markdown (``/privacy.md`` …), because a reader
//: or an assistant should not have to render the site to read a legal document.
const LEGAL_DOCUMENT_PAGES = ["privacy", "terms", "community"] as const;
const DATA_REMOVAL_PAGE = "data-removal";

function readCatalogue(page: string): Record<string, string> {
  return JSON.parse(fs.readFileSync(path.join(LOCALES_DIRECTORY, page, "en.json"), "utf8")) as Record<string, string>;
}

// The legal copy is written in Discord markdown: `## ` subheadings, `- ` list
// items and inline links. A standalone file nests the subheadings under the
// section heading and makes internal links absolute.
function standaloneLegalBody(text: string) {
  return text
    .replace(/\]\(\/(?!\/)/g, `](${SITE_URL}/`)
    .split("\n")
    .map((line) => (line.startsWith("## ") ? `### ${line.slice(3)}` : line))
    .join("\n");
}

function legalDocumentMarkdown(page: string) {
  const copy = readCatalogue(page);
  const sections: string[] = [];
  for (let index = 0; copy[`s${index}.title`]; index += 1) {
    sections.push(`## ${copy[`s${index}.title`]}`, "", standaloneLegalBody(copy[`s${index}.body`] ?? ""), "");
  }
  return [
    `# ${copy["doc.title"]}`,
    "",
    copy["doc.intro"],
    "",
    `Last updated: ${LEGAL_LAST_UPDATED_ISO}`,
    "",
    ...sections,
  ].join("\n");
}

// The removal page mixes a policy with a signed-in form, so its Markdown keeps
// the policy and points at the form for the part that needs a session.
function dataRemovalMarkdown() {
  const copy = readCatalogue("data-removal");
  const article = (title: string, body: string) => [`### ${title}`, "", standaloneLegalBody(body), ""];
  return [
    `# ${copy["heading.titleA"]} ${copy["heading.titleB"]}`,
    "",
    copy["heading.body"],
    "",
    "Deletion requests are submitted on the signed-in form at https://nikobot.cc/data-removal. This is the policy that form applies.",
    "",
    `## ${copy["policy.title"]}`,
    "",
    ...article(copy["policy.account.title"], copy["policy.account.body"]),
    ...article(copy["policy.server.title"], copy["policy.server.body"]),
    ...article(
      copy["policy.instances.title"],
      `${copy["policy.instances.bodyBefore"]} [${copy["policy.instances.link"]}](https://nikobot.cc/privacy) ${copy["policy.instances.bodyAfter"]}`,
    ),
    ...article(
      copy["policy.preserved.title"],
      `${copy["policy.preserved.bodyBefore"]} **${copy["policy.preserved.not"]}** ${copy["policy.preserved.bodyAfter"]}`,
    ),
    ...article(
      copy["policy.legal.title"],
      `${copy["policy.legal.bodyBefore"]} [owner@nikobot.cc](mailto:owner@nikobot.cc) ${copy["policy.legal.bodyAfter"]}`,
    ),
    `### ${copy["policy.review.title"]}`,
    "",
    ...["policy.review.account", "policy.review.owner", "policy.review.limit", "policy.review.ownerReview", "policy.review.irreversible"].map((key) => `- ${copy[key]}`),
    "",
    `${copy["policy.contact.before"]} [${copy["policy.contact.link"]}](https://nikobot.cc/discord) ${copy["policy.contact.after"]}`,
    "",
  ].join("\n");
}

function writeLegalMarkdown(dist: string): Record<string, string> {
  const pages: Record<string, string> = Object.fromEntries(
    LEGAL_DOCUMENT_PAGES.map((page) => [page, legalDocumentMarkdown(page)]),
  );
  pages[DATA_REMOVAL_PAGE] = dataRemovalMarkdown();
  fs.mkdirSync(path.join(dist, "legal"), { recursive: true });
  for (const [slug, markdown] of Object.entries(pages)) {
    fs.writeFileSync(path.join(dist, "legal", `${slug}.md`), markdown);
  }
  return pages;
}

function docsInCategory(docs: DocEntry[], category: string) {
  return docs
    .filter((doc) => doc.category === category)
    .sort((a, b) => a.order - b.order || a.slug.localeCompare(b.slug));
}

//: A page's own Markdown starts at `#`. Inside llms-full it sits under a `##`
//: section, so every heading moves down to keep the outline nested.
function demoteHeadings(markdown: string, levels = 2) {
  return markdown.replace(/^(#{1,6}) /gm, (_, hashes: string) =>
    `${"#".repeat(Math.min(6, hashes.length + levels))} `,
  );
}

// ``llms-full.txt`` is the same Markdown a reader gets from each page's own .md
// URL, concatenated in the order the index lists it.
function writeLlmsFull(dist: string, docs: DocEntry[], legalPages: Record<string, string>) {
  const pages = (entries: string[]) => entries.map((entry) => demoteHeadings(entry).trim()).join("\n\n---\n\n");
  const orderedDocs = LLMS_DOC_GROUPS.flatMap(({ id }) => docsInCategory(docs, id));
  const legal = ["privacy", "terms", "community", DATA_REMOVAL_PAGE].map((slug) => legalPages[slug]);
  const index = [
    "# Niko — full documentation",
    "",
    `> ${LLMS_SUMMARY}`,
    "",
    ...LLMS_OVERVIEW.flatMap((paragraph) => [paragraph, ""]),
    "This file contains the complete Markdown of every documentation page, legal page and changelog entry listed in https://nikobot.cc/llms.txt. Commands are generated from the live bot registry, so they are not repeated here: https://nikobot.cc/commands.md",
    "",
    "## Documentation",
    "",
    pages(orderedDocs.map((doc) => doc.markdown)),
    "",
    "## Legal",
    "",
    pages(legal),
    "",
    "## Changelog",
    "",
    pages(CHANGELOG.map(changelogMarkdown)),
    "",
    "## Optional",
    "",
    ...LLMS_OPTIONAL_LINKS.map((link) => `- [${link.title}](${link.url}) — ${link.summary}`),
    "",
  ].join("\n");
  fs.writeFileSync(path.join(dist, "llms-full.txt"), index);
}

function writeMachineReadableContent(dist: string) {
  const docs: DocEntry[] = [];
  for (const file of fs.readdirSync(DOC_CONTENT_DIRECTORY).filter((name: string) => name.endsWith(".mdx"))) {
    const source = fs.readFileSync(path.join(DOC_CONTENT_DIRECTORY, file), "utf8");
    const frontmatter = source.match(/^---\r?\n([\s\S]*?)\r?\n---\r?\n([\s\S]*)$/);
    if (!frontmatter) throw new Error(`Invalid MDX frontmatter in ${file}`);
    const values = new Map<string, string>();
    for (const line of frontmatter[1].split(/\r?\n/)) {
      const field = line.match(DOC_FRONTMATTER_FIELD);
      if (field) values.set(field[1], field[2]);
    }
    const slug = readFrontmatterString(values, "slug", file);
    const title = readFrontmatterString(values, "title", file);
    const body = frontmatter[2].trim();
    const markdown = `${body.startsWith("#") ? "" : `# ${title}\n\n`}${body}\n`;
    docs.push({
      slug,
      title,
      excerpt: readFrontmatterString(values, "excerpt", file),
      category: readFrontmatterString(values, "category", file),
      order: Number(values.get("order") ?? 0),
      markdown,
    });
    const markdownPath = path.join(dist, "docs", `${slug}.md`);
    fs.mkdirSync(path.dirname(markdownPath), { recursive: true });
    fs.writeFileSync(markdownPath, markdown);
  }

  // The docs center groups by category, so the index does too: one list per
  // section, in the section's own order, each page with the excerpt that
  // describes it. A category with no pages is simply left out.
  const docSections = LLMS_DOC_GROUPS.flatMap(({ id, label }) => {
    const entries = docsInCategory(docs, id);
    if (!entries.length) return [];
    return [
      `### ${label}`,
      "",
      ...entries.map((doc) => `- [${doc.title}](https://nikobot.cc/docs/${doc.slug}.md) — ${doc.excerpt}`),
      "",
    ];
  });

  const changelogLinks = CHANGELOG.map((entry) => {
    const markdownPath = path.join(dist, "changelog", `${entry.slug}.md`);
    fs.mkdirSync(path.dirname(markdownPath), { recursive: true });
    fs.writeFileSync(markdownPath, changelogMarkdown(entry));
    return `- [${entry.title}](https://nikobot.cc/changelog/${entry.slug}.md) — ${entry.summary}`;
  });

  const index = [
    "# Niko",
    "",
    `> ${LLMS_SUMMARY}`,
    "",
    ...LLMS_OVERVIEW.flatMap((paragraph) => [paragraph, ""]),
    "## Features",
    "",
    ...LLMS_FEATURES.map((feature) => `- **${feature.name}** — ${feature.summary}`),
    "",
    "## Commands",
    "",
    "Niko answers slash commands, prefix commands, hybrids and context menus. The groups below are the current surface; the dashboard's live command directory is the source of truth.",
    "",
    ...LLMS_COMMANDS.map((group) => `- **${group.area}** — ${group.commands}`),
    "",
    "## Getting started",
    "",
    ...LLMS_GETTING_STARTED.map((link) => `- [${link.title}](${link.url}) — ${link.summary}`),
    "",
    "## Documentation",
    "",
    ...docSections,
    "## Changelog",
    "",
    "Every release, newest first. The same notes are browsable at https://nikobot.cc/changelog.",
    "",
    ...changelogLinks,
    "",
    "## Optional",
    "",
    ...LLMS_OPTIONAL_LINKS.map((link) => `- [${link.title}](${link.url}) — ${link.summary}`),
    "",
  ].join("\n");
  fs.writeFileSync(path.join(dist, "llms.txt"), index);
  writeLlmsFull(dist, docs, writeLegalMarkdown(dist));
}

// The changelog is one JSON file per entry in `src/content/changelog/`, named
// after its slug. The dashboard globs the same folder, so a new entry is a new
// file on both sides and neither keeps a list to update.
function changelogEntries(): ChangelogEntry[] {
  return sortChangelog(
    fs.readdirSync(CHANGELOG_CONTENT_DIRECTORY)
      .filter((file: string) => file.endsWith(".json"))
      .map((file: string) =>
        parseChangelogEntry(
          JSON.parse(fs.readFileSync(path.join(CHANGELOG_CONTENT_DIRECTORY, file), "utf8")),
          file,
        ),
      ),
  );
}

const CHANGELOG = changelogEntries();

// `landing: true` marks the pages that pitch Niko itself — they carry the live
// command, server, and member counts in their Discord embed.
const PAGE_METADATA: PageMetadata[] = [
  { path: "/", title: "Niko — Discord companion", description: DEFAULT_DESCRIPTION, section: "Discord companion", landing: true },
  { path: "/commands", title: "Commands — Niko", description: "Browse every slash, prefix, hybrid, and context command available in Niko.", section: "Command reference", landing: true },
  { path: "/team", title: "Team — Niko", description: "Meet the owners, developers, moderators, support staff, and creatives behind Niko.", section: "Niko team" },
  { path: "/team/apply", title: "Join the Niko Team — Staff Applications", description: "Explore open staff roles and apply to help build a safer, friendlier Niko community.", section: "Staff applications" },
  { path: "/status", title: "Status — Niko", description: "Live uptime, latency, shard and cog health, hosting figures, and translation coverage for Niko.", section: "Live status" },
  { path: "/leaderboard", title: "Global Economy Leaderboard — Niko", description: "See the global Niko economy standings and discover who has earned the most coins.", section: "Global leaderboard" },
  // The base copy for a server's own board, `/levels/<id>`. The backend
  // renders that page from the server it belongs to (guild name, icon,
  // member and ranked counts), so this entry is only what non-Discord
  // clients and an unknown server see.
  { path: "/levels", title: "Server Leaderboard — Niko", description: "Live leveling standings for one Discord server, ranked by level and XP.", section: "Server leaderboard" },
  { path: "/support", title: "Support — Niko", description: "Find answers, browse Niko documentation, and connect with the community for help.", section: "Niko support", landing: true },
  { path: "/discord", title: "Niko support server", description: "Join the official Niko Discord support server for help, community updates, and feedback.", section: "Join the community", landing: true },
  // Invite-only partnership program info (the old global ad link).
  { path: "/discord/partnership", title: "Niko partnerships — invite only", description: "Niko server partnerships are invite-only: priority support, 25% off Premium, a support-server ad, and a custom partner link for every approved server.", section: "Partnership program" },
  // Base copy for a partner's own landing page, /partner/<slug> and
  // partner.nikobot.cc/<slug>. The backend overrides the title and description
  // with the partner's server name when the slug is active.
  { path: "/partner", title: "Official Niko partner", description: "An official Niko partner community. Add Niko to your Discord server for moderation, tickets, leveling, music, games and more.", section: "Official partner" },
  { path: "/docs", title: "Documentation — Niko", description: "Guides, command references, and practical tips for getting the most out of Niko.", section: "Documentation center" },
  { path: "/developers", title: "Developer documentation — Niko API v1", description: "The Niko API v1 reference: access requests, scoped API keys, endpoints, errors, and developer policies.", section: "Developer documentation" },
  { path: "/developers/quickstart", title: "Quickstart — Niko API v1", description: "Request developer access, accept the guidelines, create a scoped key, and make your first Niko API request.", section: "Developer documentation" },
  { path: "/developers/authentication", title: "Authentication — Niko API v1", description: "Send scoped bearer keys, understand the key lifecycle, and keep credentials out of client code.", section: "Developer documentation" },
  { path: "/developers/versioning", title: "Versioning — Niko API v1", description: "Use the versioned Niko API base URL, API subdomain paths, and stable Discord snowflake IDs.", section: "Developer documentation" },
  { path: "/developers/applications", title: "Applications & verification — Niko API v1", description: "Register a bot, verify it with a Discord Developer Portal screenshot, and bind reviewed keys to it.", section: "Developer documentation" },
  { path: "/developers/scopes", title: "Permissions — Niko API v1", description: "The scoped permissions available to Niko API integrations and how endpoint enforcement works.", section: "Developer documentation" },
  { path: "/developers/endpoints", title: "API reference — Niko API v1", description: "Every Niko API v1 endpoint, its required scope, pagination, and privacy behavior.", section: "Developer documentation" },
  { path: "/developers/endpoints/economy", title: "Economy API — Niko API v1", description: "Read the global economy leaderboard or one user's economy profile with economy:read.", section: "Developer documentation" },
  { path: "/developers/endpoints/leveling", title: "Leveling API — Niko API v1", description: "Read server and member leveling data, or write migrated XP and levels with levels:write.", section: "Developer documentation" },
  { path: "/developers/endpoints/users", title: "Users API — Niko API v1", description: "Resolve public Discord profile details for a known user ID with users:read.", section: "Developer documentation" },
  { path: "/developers/endpoints/warnings", title: "Warnings API — Niko API v1", description: "Read and synchronize guild warning cases for shared guilds with warns:read and warns:write.", section: "Developer documentation" },
  { path: "/developers/endpoints/blacklist", title: "Blacklist API — Niko API v1", description: "Read Niko's sensitive user and server blacklist records, and write trusted entries with blacklist:write.", section: "Developer documentation" },
  { path: "/developers/webhooks", title: "Webhooks — Niko API v1", description: "Receive signed, guild-filtered warning events with retries and HMAC signature verification.", section: "Developer documentation" },
  { path: "/developers/rate-limits", title: "Rate limits & appeals — Niko API v1", description: "Niko's IP request limits, automated abuse detection, account suspension, and the Discord appeal process.", section: "Developer documentation" },
  { path: "/developers/maintenance", title: "Maintenance — Niko API v1", description: "How Niko API endpoints answer during owner-scheduled maintenance, and how to retry safely.", section: "Developer documentation" },
  { path: "/developers/errors", title: "Errors — Niko API v1", description: "Niko API error codes, report references, status codes, retry guidance, and safe debugging details.", section: "Developer documentation" },
  { path: "/developers/policies", title: "Developer policies — Niko API v1", description: "The privacy, security, write-access, and data-handling rules for Niko API developers.", section: "Developer documentation" },
  { path: "/developers/support", title: "Developer support — Niko API v1", description: "Request API access or report a security incident through a Niko support ticket.", section: "Developer documentation" },
  { path: "/changelog", title: "Changelog — Niko", description: "A clear record of every improvement, fix, and new feature added to Niko.", section: "What's new" },
  { path: "/privacy", title: "Privacy policy — Niko", description: "Learn what information Niko uses and how it supports Discord communities.", section: "Niko legal" },
  { path: "/terms", title: "Terms of service — Niko", description: "The terms that apply when you use Niko in a Discord server.", section: "Niko legal" },
  { path: "/data-removal", title: "Data removal — Niko", description: "Request deletion of your Niko account data or a server you own, and read the strict policy that protects moderation records.", section: "Privacy" },
  { path: "/community", title: "Community policy — Niko", description: "The community expectations for every server using Niko.", section: "Niko legal" },
  { path: "/gift", title: "Gift Niko Premium — Niko", description: "Buy a Niko Premium gift link and let the recipient apply it to any server they are in.", section: "Premium gifting" },
  ...docsMetadata(),
  ...CHANGELOG.map(metadataForChangelog),
];

const CARD_WIDTH = 1200;
const CARD_HEIGHT = 630;
const CARD_CONTENT_X = 112;
const CARD_CONTENT_RIGHT = 1088;
const CARD_FONT_DIRECTORY = path.resolve(fileURLToPath(new URL(".", import.meta.url)), "../node_modules/@fontsource/inter/files");
// The card's logo is the bot's own face, read from the site's public config.
const BOT_AVATAR_CONFIG_URL = "https://nikobot.cc/api/config";
const BOT_AVATAR_TIMEOUT_MS = 8000;

// A card is laid out once, from measured Inter metrics, and then written twice:
// as native <text> for the SVG card and as outlined glyph paths for the PNG.
// One layout for both is what keeps the two from drifting apart.
type CardText = {
  value: string;
  x: number;
  baseline: number;
  size: number;
  weight: 400 | 700;
  fill: string;
  anchor?: "start" | "middle" | "end";
  tracking?: number;
};

let cardFonts: Record<400 | 700, any> | null = null;

function loadCardFonts() {
  cardFonts ??= {
    400: fontkit.create(fs.readFileSync(path.join(CARD_FONT_DIRECTORY, "inter-latin-400-normal.woff"))),
    700: fontkit.create(fs.readFileSync(path.join(CARD_FONT_DIRECTORY, "inter-latin-700-normal.woff"))),
  };
  return cardFonts;
}

function measureText(font: any, text: string, size: number, tracking = 0) {
  const run = font.layout(text);
  const scale = size / font.unitsPerEm;
  const width = run.glyphs.reduce((total: number, glyph: any, index: number) => total + (run.positions[index]?.xAdvance || glyph.advanceWidth) * scale, 0);
  return width + tracking * Math.max(0, run.glyphs.length - 1);
}

// Breaks *text* into at most *maxLines* lines that fit *maxWidth*, measured in
// the real font instead of guessed from a character count, and ends a truncated
// last line with an ellipsis rather than letting it run off the card.
function wrapText(font: any, text: string, size: number, tracking: number, maxWidth: number, maxLines: number) {
  const lines: string[] = [];
  let line = "";
  for (const word of text.split(/\s+/).filter(Boolean)) {
    const candidate = line ? `${line} ${word}` : word;
    if (line && measureText(font, candidate, size, tracking) > maxWidth) {
      lines.push(line);
      line = word;
    } else {
      line = candidate;
    }
  }
  if (line) lines.push(line);
  if (lines.length <= maxLines) return lines;
  const kept = lines.slice(0, maxLines);
  let last = kept[kept.length - 1];
  while (last && measureText(font, `${last}…`, size, tracking) > maxWidth) {
    last = last.replace(/\s+\S*$/, "");
  }
  kept[kept.length - 1] = `${last}…`;
  return kept;
}

// The avatar is fetched once per build and inlined into every card, so an .svg
// card stays self-contained when it is opened on its own. Production sits
// behind Cloudflare, where the request can be challenged, and a build can run
// offline — both mean no avatar, and the card keeps the monogram tile rather
// than failing the build or baking a picture that is not the bot's.
let botAvatar: { dataUri: string | null } | null = null;

async function botAvatarDataUri(): Promise<string | null> {
  if (botAvatar) return botAvatar.dataUri;
  let dataUri: string | null = null;
  try {
    const configResponse = await fetch(BOT_AVATAR_CONFIG_URL, {
      signal: AbortSignal.timeout(BOT_AVATAR_TIMEOUT_MS),
      headers: { accept: "application/json" },
    });
    const config = configResponse.ok ? await configResponse.json() : null;
    const avatarUrl = typeof config?.bot_avatar_url === "string" ? config.bot_avatar_url : "";
    if (avatarUrl.startsWith("https://")) {
      const source = new URL(avatarUrl);
      source.searchParams.set("size", "256");
      const imageResponse = await fetch(source, { signal: AbortSignal.timeout(BOT_AVATAR_TIMEOUT_MS) });
      if (imageResponse.ok) {
        const png = await sharp(new Uint8Array(await imageResponse.arrayBuffer()))
          .resize(160, 160, { fit: "cover" })
          .png({ palette: true, compressionLevel: 9 })
          .toBuffer();
        dataUri = `data:image/png;base64,${png.toString("base64")}`;
      }
    }
  } catch {
    dataUri = null;
  }
  botAvatar = { dataUri };
  return dataUri;
}

function cardLayout(metadata: PageMetadata, hasAvatar: boolean): CardText[] {
  const fonts = loadCardFonts();
  const title = metadata.title.replace(/ — Niko( docs| changelog)?$/, "");
  const titleLines = wrapText(fonts[700], title, 60, -1.2, CARD_CONTENT_RIGHT - CARD_CONTENT_X, 2);
  // The whole description is wrapped, so anything that does not fit three lines
  // ends on a word boundary with an ellipsis instead of mid-word.
  const descriptionLines = wrapText(fonts[400], metadata.description, 23, 0, 936, 3);
  // Short cards would otherwise leave one large void above the footer, so the
  // text block drifts down into the middle of the card — never far enough to
  // run into the hairline, which is why the shift is capped.
  const baseTitleBaseline = 290;
  const blockBottom = baseTitleBaseline + (titleLines.length - 1) * 72 + 56 + Math.max(0, descriptionLines.length - 1) * 34 + 10;
  const titleBaseline = baseTitleBaseline + Math.min(48, Math.max(0, Math.floor((498 - blockBottom) / 2)));
  const texts: CardText[] = [
    { value: "niko", x: 202, baseline: 147, size: 33, weight: 700, fill: "#eef6f2", tracking: -0.8 },
  ];
  // The monogram is the fallback logo; the avatar covers the same tile when
  // the build could reach one.
  if (!hasAvatar) {
    texts.unshift({ value: "N", x: 148, baseline: 148, size: 32, weight: 700, fill: "#07231b", anchor: "middle" });
  }
  if (metadata.section) {
    texts.push({ value: metadata.section.toUpperCase(), x: CARD_CONTENT_RIGHT, baseline: 143, size: 17, weight: 700, fill: "#8bd5b1", anchor: "end", tracking: 2.6 });
  }
  titleLines.forEach((value, index) => texts.push({ value, x: CARD_CONTENT_X, baseline: titleBaseline + index * 72, size: 60, weight: 700, fill: "#f5faf7", tracking: -1.2 }));
  const descriptionBaseline = titleBaseline + (titleLines.length - 1) * 72 + 56;
  descriptionLines.forEach((value, index) => texts.push({ value, x: CARD_CONTENT_X, baseline: descriptionBaseline + index * 34, size: 23, weight: 400, fill: "#a2b3ac" }));
  texts.push({ value: "nikobot.cc", x: CARD_CONTENT_X, baseline: 552, size: 18, weight: 400, fill: "#82948d", tracking: 0.6 });
  return texts;
}

function createOgCardSvg(texts: CardText[], avatar: string | null) {
  const logo = avatar
    ? `<image href="${avatar}" x="112" y="100" width="72" height="72" preserveAspectRatio="xMidYMid slice" clip-path="url(#tile-clip)"/><rect x="112" y="100" width="72" height="72" rx="22" fill="none" stroke="#ffffff" stroke-opacity=".18"/>`
    : `<rect x="112" y="100" width="72" height="72" rx="22" fill="url(#tile)"/>`;
  const textSvg = texts.map((item) => {
    const anchor = item.anchor ? ` text-anchor="${item.anchor}"` : "";
    const tracking = item.tracking ? ` letter-spacing="${item.tracking}"` : "";
    return `<text x="${item.x}" y="${item.baseline}" fill="${item.fill}" font-family="Inter,sans-serif" font-size="${item.size}" font-weight="${item.weight}"${anchor}${tracking}>${escapeHtml(item.value)}</text>`;
  }).join("");
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${CARD_WIDTH}" height="${CARD_HEIGHT}" viewBox="0 0 ${CARD_WIDTH} ${CARD_HEIGHT}">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#08120f"/><stop offset=".55" stop-color="#070d0f"/><stop offset="1" stop-color="#0d1719"/></linearGradient>
    <linearGradient id="tile" x1="0" y1="0" x2="0" y2="1"><stop stop-color="#a9efcd"/><stop offset="1" stop-color="#5fbd93"/></linearGradient>
    <radialGradient id="glow" gradientUnits="userSpaceOnUse" cx="985" cy="-40" r="610"><stop stop-color="#8bd5b1" stop-opacity=".2"/><stop offset="1" stop-color="#8bd5b1" stop-opacity="0"/></radialGradient>
    <pattern id="dots" width="32" height="32" patternUnits="userSpaceOnUse"><circle cx="2" cy="2" r="1.5" fill="#d9f2e6" fill-opacity=".05"/></pattern>
    <clipPath id="tile-clip"><rect x="112" y="100" width="72" height="72" rx="22"/></clipPath>
  </defs>
  <rect width="${CARD_WIDTH}" height="${CARD_HEIGHT}" fill="url(#bg)"/>
  <rect width="${CARD_WIDTH}" height="${CARD_HEIGHT}" fill="url(#dots)"/>
  <circle cx="1128" cy="632" r="250" fill="none" stroke="#8bd5b1" stroke-opacity=".1"/>
  <circle cx="1128" cy="632" r="168" fill="none" stroke="#8bd5b1" stroke-opacity=".07"/>
  <rect width="${CARD_WIDTH}" height="${CARD_HEIGHT}" fill="url(#glow)"/>
  <rect x="56" y="52" width="1088" height="526" rx="34" fill="#ffffff" fill-opacity=".035" stroke="#ffffff" stroke-opacity=".09"/>
  ${logo}
  <path d="M112 508H1088" stroke="#ffffff" stroke-opacity=".08"/>
  <rect x="1012" y="524" width="76" height="40" rx="20" fill="#8bd5b1" fill-opacity=".1" stroke="#8bd5b1" stroke-opacity=".22"/>
  <circle cx="1036" cy="544" r="3.6" fill="#8bd5b1" fill-opacity=".9"/>
  <circle cx="1050" cy="544" r="3.6" fill="#8bd5b1" fill-opacity=".65"/>
  <circle cx="1064" cy="544" r="3.6" fill="#8bd5b1" fill-opacity=".42"/>
  ${textSvg}
</svg>`;
}

function pathForText(font: any, text: string, x: number, baseline: number, size: number, fill: string, anchor: "start" | "middle" | "end", tracking: number) {
  const run = font.layout(text);
  const scale = size / font.unitsPerEm;
  let cursor = x;
  if (anchor !== "start") {
    const width = measureText(font, text, size, tracking);
    cursor = anchor === "middle" ? x - width / 2 : x - width;
  }
  return run.glyphs.map((glyph: any, index: number) => {
    const advance = (run.positions[index]?.xAdvance || glyph.advanceWidth) * scale;
    const path = `<path d="${glyph.path.toSVG()}" transform="translate(${cursor} ${baseline}) scale(${scale} ${-scale})" fill="${fill}"/>`;
    cursor += advance + tracking;
    return path;
  }).join("");
}

function createRasterTextPaths(texts: CardText[]) {
  const fonts = loadCardFonts();
  return texts.map((item) => pathForText(fonts[item.weight], item.value, item.x, item.baseline, item.size, item.fill, item.anchor ?? "start", item.tracking ?? 0)).join("");
}

const CARD_MEMORY_RELEASE_INTERVAL = 4;
let gcForCards: (() => void) | null | undefined;

// resvg keeps each rendered RGBA buffer in native memory until its wrapper is
// finalized. Finalizers run on the event loop after a GC, so release cards in
// small batches instead of holding every rendered image in memory.
async function releaseCardMemory() {
  if (gcForCards === undefined) {
    gcForCards = null;
    try {
      v8.setFlagsFromString("--expose-gc");
      const gc = vm.runInNewContext("gc");
      if (typeof gc === "function") gcForCards = gc as () => void;
    } catch {
      gcForCards = null;
    }
  }
  gcForCards?.();
  await new Promise<void>((resolve) => setImmediate(resolve));
}

function writeOgCardFiles(svgPath: string, pngPath: string, metadata: PageMetadata, avatar: string | null) {
  const layout = cardLayout(metadata, Boolean(avatar));
  const svg = createOgCardSvg(layout, avatar);
  fs.mkdirSync(path.dirname(svgPath), { recursive: true });
  fs.writeFileSync(svgPath, svg);
  // Remove native SVG text before adding outlined glyph paths so the PNG
  // contains each label only once. The SVG card retains its native text.
  const rasterSvg = svg
    .replace(/<text[^>]*>.*?<\/text>/gs, "")
    .replace("</svg>", `${createRasterTextPaths(layout)}</svg>`);
  const png = new Resvg(rasterSvg, {
    fitTo: { mode: "width", value: 1200 },
    font: { loadSystemFonts: false },
  }).render().asPng();
  fs.writeFileSync(pngPath, png);
}

function staticMetadataPlugin(): Plugin {
  let buildStarted = false;
  let buildFailed = false;
  return {
    name: "niko-static-social-metadata",
    buildStart() {
      buildStarted = true;
    },
    buildEnd(error) {
      if (error) buildFailed = true;
    },
    async closeBundle() {
      // Rollup still runs closeBundle after a failed build. A failure before
      // Rollup starts (for example, while emptying dist) never reaches
      // buildEnd, so a missing buildStart is also treated as a failed build.
      // Generating cards there would write into a half-cleaned dist and print
      // a progress bar for work the failed build never produced.
      if (!buildStarted || buildFailed) return;
      // The favicon and every PWA icon are generated before the build by
      // scripts/prebuild/generate_site_icons.mjs, so the public directory already holds
      // the final PNGs Vite copies into dist.
      const dist = path.resolve(fileURLToPath(new URL(".", import.meta.url)), "../src/website/dist");
      writeMachineReadableContent(dist);
      // One HTML shell is served for every route and decorated per request by
      // the backend, so nothing here writes a page.
      writeSocialPagesManifest(dist);
      const totalPages = PAGE_METADATA.length;
      const progressStartedAt = Date.now();
      const colorEnabled = Boolean(process.stdout.isTTY)
        && !("NO_COLOR" in process.env)
        && process.env.TERM !== "dumb";
      const paint = (code: string, value: string) => colorEnabled ? `\u001b[${code}m${value}\u001b[0m` : value;
      const barWidth = Math.max(8, Math.min(30, (process.stdout.columns ?? 80) - 52));
      const avatar = await botAvatarDataUri();
      for (const [index, metadata] of PAGE_METADATA.entries()) {
        const route = metadata.path === "/" ? "" : metadata.path.slice(1);
        const assetPath = route || "home";
        const svgPath = path.join(dist, "og", `${assetPath}.svg`);
        const pngPath = path.join(dist, "og", `${assetPath}.png`);
        writeOgCardFiles(svgPath, pngPath, metadata, avatar);
        const completed = index + 1;
        if (completed % CARD_MEMORY_RELEASE_INTERVAL === 0 || completed === totalPages) {
          await releaseCardMemory();
        }
        const ratio = completed / Math.max(1, totalPages);
        const percent = Math.round(ratio * 100);
        const filled = completed === totalPages
          ? barWidth
          : Math.max(1, Math.round(ratio * barWidth));
        const empty = Math.max(0, barWidth - filled);
        const elapsedMs = Date.now() - progressStartedAt;
        const elapsed = elapsedMs < 10_000 ? `${(elapsedMs / 1000).toFixed(1)}s` : `${Math.round(elapsedMs / 1000)}s`;
        const count = `${String(completed).padStart(String(totalPages).length)}/${totalPages}`;
        const plainBar = `${"#".repeat(filled)}${"-".repeat(empty)}`;
        // A sage-to-mint bar with a dim track, matching the dashboard palette
        // instead of the old cyan/green terminal defaults.
        const coloredBar = `${
          filled > 1 ? paint("38;5;115", "█".repeat(filled - 1)) : ""
        }${
          filled > 0 ? paint("1;38;5;157", "█") : ""
        }${
          empty > 0 ? paint("38;5;238", "░".repeat(empty)) : ""
        }`;
        const line = colorEnabled
          ? `${paint("38;5;245", "Open Graph cards")} ${paint("38;5;240", "[")}${coloredBar}${paint("38;5;240", "]")} ${paint("1;38;5;115", `${String(percent).padStart(3)}%`)}  ${paint("38;5;250", count)}  ${paint("38;5;238", "·")}  ${paint("38;5;245", elapsed)}`
          : `Open Graph cards [${plainBar}] ${String(percent).padStart(3)}%  ${count}  ·  ${elapsed}`;
        if (process.stdout.isTTY) {
          process.stdout.write(`\r\u001b[2K${line}`);
          if (completed === totalPages) process.stdout.write("\n");
        } else if (completed === totalPages) {
          process.stdout.write(`${line}\n`);
        }
      }
    },
  };
}

export default defineConfig({
  root: "web",
  plugins: [react(), staticMetadataPlugin()],
  server: { host: "0.0.0.0", port: 5000, allowedHosts: true },
  build: { outDir: "../src/website/dist", emptyOutDir: true },
});
