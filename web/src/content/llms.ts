// The prose half of the machine-readable index at /llms.txt. The documentation
// and changelog sections are generated from their content folders; everything
// here explains what Niko is and does, so it is written by hand and belongs
// beside the other content that describes the product.

export const LLMS_SUMMARY =
  "Niko is the warm, capable Discord companion for communities that care: self-hostable moderation, leveling, economy, music, tickets, giveaways, social feeds, AI, and a full web dashboard in one bot.";

export const LLMS_OVERVIEW = [
  "Niko is a self-hosted Discord bot and companion app for community servers. It is built for communities that want thoughtful moderation, engaging social features, and a dashboard that reflects how their server is actually doing, without handing that control to someone else's hosted service.",
  "The project ships as one deployment: a supervisor process that owns the public port and the update/rollback path, a gateway bot, a Flask API, and a React dashboard. The bot, the API and the dashboard share one database, so a setting changed in the dashboard applies in Discord immediately. Python 3.10+ and discord.py 2.7+ run the bot, Flask serves the API and the site, React 18 with TypeScript and Vite build the dashboard, and MongoDB is used when configured with SQLite and JSON fallbacks.",
  "Niko is free for every server. Niko Premium is an optional paid per-server subscription with four perks: AI image moderation for every image posted in the server, a custom per-server economy (own currency name and symbol, starting balance, card accent, and lottery channel, separate from the global economy), server backups (roles, channels, permissions, emojis, stickers, icon, Niko settings, custom economy, and moderation records), and early access to new and experimental features such as the local autoplay music algorithm. Creating and updating backups needs premium, but restoring a backup is always free so an owner can recover after a deletion, nuke, or takeover. Moderation, the global economy, leveling, tickets, giveaways, music, social features and the dashboard stay free. Niko also has a documented developer platform at https://nikobot.cc/developers, where integrations read and write server data through scoped API keys and signed webhooks.",
  "Every documentation page, legal page and changelog entry linked below is also served as plain Markdown by appending .md to its URL, so an assistant can read the full text without scraping rendered pages. A single file containing all of it is at https://nikobot.cc/llms-full.txt, and the command reference is generated from the live bot registry at https://nikobot.cc/commands.md.",
];

export type LlmsFeature = { name: string; summary: string };

export const LLMS_FEATURES: LlmsFeature[] = [
  {
    name: "Moderation and safety",
    summary:
      "Kick, ban, mute, tempmute, warn, purge, slowmode and channel lockdown, with case history, per-server exemption lists and moderation logs. AutoMod catches spam, invite links, blocked words, mass mentions, join raids and external-app abuse, and Niko Premium adds AI NSFW image filtering. Owner staff can blacklist servers with a reversible lockdown and hear appeals.",
  },
  {
    name: "Leveling and economy",
    summary:
      "Per-message XP with configurable curves, role rewards, rank cards and live server leaderboards at /levels/<server id>. The account-wide economy covers jobs, banking and interest, daily streaks, shops and collectibles, crime and robbery, a weekly lottery, achievements, top.gg voting rewards, and a global leaderboard with a privacy control. Niko Premium servers can run a separate custom economy with their own currency, starting balance, card accent, and lottery channel, create server backups that stay restorable for free after a server is deleted, and get early access to new and experimental features such as the local autoplay music algorithm.",
  },
  {
    name: "Music and voice",
    summary:
      "Lavalink playback with queue, loop, shuffle, volume and seek, YouTube, Spotify and direct URL support, and live now-playing cards. A shared music room adds a DJ role and collaborative playlists, the now-playing panel can launch a Discord Activity player, Last.fm linking adds listening cards and server music boards, and VoiceMaster creates temporary voice channels.",
  },
  {
    name: "Tickets and support",
    summary:
      "Persistent ticket panels with categories, support roles and private ticket channels. Every ticket can be rendered as a Discord-styled HTML transcript, viewed on the web or downloaded as TXT, HTML, CSV or JSON.",
  },
  {
    name: "Community and social",
    summary:
      "Giveaways with account-age, server-age, role and booster requirements plus giveaway bans; polls, suggestions with voting, a starboard, custom tags, birthdays, reminders, AFK, highlights and message sniping. Boost and unboost announcements are customizable and boosters can style and share personal roles. The social notifier posts YouTube, Twitch, X, TikTok, Bluesky and Reddit updates, and roleplay commands can be blocked per member.",
  },
  {
    name: "AI companion",
    summary:
      "OpenAI-compatible chat with per-server and per-user memory, a configurable name, identity and tone for each server, image generation, translation, definitions and AI-assisted error reports.",
  },
  {
    name: "Logging",
    summary:
      "Per-category server event logs with rich embeds, image attachments, avatar-change tracking and detailed audit trails, kept reliable during busy periods.",
  },
  {
    name: "Web dashboard",
    summary:
      "Discord OAuth sign-in, per-server settings, a server-profile editor for Niko's own name, images, bio and colors, analytics and server pulse, personal economy and achievement tabs, staff application forms, a staff workspace, owner billing, live command directory and a public status page with owner-only maintenance mode.",
  },
  {
    name: "Developer platform",
    summary:
      "A versioned API v1 with scoped keys for economy, leveling, users, warnings and blacklist data, signed warning webhooks with retries, a developer portal for applications, one-time keys, request logs and webhooks, and a verified-application process for bots that share server data.",
  },
  {
    name: "Operations and self-hosting",
    summary:
      "A supervisor keeps the public port and /health up while the database, dashboard and gateway children restart independently, and owns updates with rollback. Optional Cloudflare Workers proxy Discord egress with latency and error telemetry, and a request-record store plus honeypot guard document and answer intrusion attempts.",
  },
];

export type LlmsCommandGroup = { area: string; commands: string };

export const LLMS_COMMANDS: LlmsCommandGroup[] = [
  { area: "Economy", commands: "`/balance` `/daily` `/work` `/job` `/shop` `/bank` `/lottery` `/pay` `/crime` `/rob`" },
  { area: "Leveling", commands: "`/leveling rank` `/leveling leaderboard` `/leveling panel` `/leveling config`" },
  { area: "Music", commands: "`/play` `/nowplaying` `/queue` `/skip` `/stop` `/loop` `/shuffle` `/volume`" },
  { area: "Moderation", commands: "`/kick` `/ban` `/warn` `/mute` `/purge` `/automod` `/whitelist`" },
  { area: "Giveaways", commands: "`/giveaway start` `/giveaway end` `/giveaway reroll` `/giveaway list`" },
  { area: "Tickets", commands: "`/ticket panel` `/ticket config` `/close` `/delete`" },
  { area: "Community", commands: "`/poll` `/suggest` `/starboard` `/tag` `/birthday` `/highlight` `/notifier`" },
  { area: "AI", commands: "`/favor` `/memory` `/imagine` `/translate` `/define`, plus @Niko mentions" },
  { area: "Fun", commands: "`/hug` `/pat` `/boop` `/meme` `/cat` `/afk` `/snipe`" },
  { area: "Utility", commands: "`/remind` `/serverinfo` `/userinfo` `/avatar` `/prefix` `/language`" },
  { area: "Admin", commands: "`/reload` `/sync` `/emojisync` `/onboarding` `/voicemaster` `/trigger`" },
];

export type LlmsLink = { title: string; url: string; summary: string };

export const LLMS_GETTING_STARTED: LlmsLink[] = [
  {
    title: "Add Niko to a server",
    url: "https://discord.com/oauth2/authorize?client_id=1520558530472448170",
    summary: "The current Discord OAuth invite for Niko.",
  },
  {
    title: "Quick start guide",
    url: "https://nikobot.cc/docs/tips-getting-started.md",
    summary: "Invite Niko, verify permissions, and enable the features a server needs.",
  },
  {
    title: "Setup and permissions",
    url: "https://nikobot.cc/docs/setup-and-permissions.md",
    summary: "Grant only the permissions the enabled features use, and check role hierarchy first.",
  },
  {
    title: "Using the web dashboard",
    url: "https://nikobot.cc/docs/dashboard.md",
    summary: "Sign in with Discord, pick a server you can manage, and configure it from the web.",
  },
  {
    title: "Command reference",
    url: "https://nikobot.cc/commands.md",
    summary: "Every slash, prefix, hybrid and context command in the live registry, as Markdown.",
  },
  {
    title: "Developer documentation",
    url: "https://nikobot.cc/developers",
    summary: "The API v1 reference: access requests, scoped keys, endpoints, webhooks and policies.",
  },
  {
    title: "Support server",
    url: "https://nikobot.cc/discord",
    summary: "Ask for help, report bugs, and follow Niko's updates.",
  },
];

export const LLMS_OPTIONAL_LINKS: LlmsLink[] = [
  { title: "Status", url: "https://nikobot.cc/status", summary: "Live uptime, latency, shard and cog health, and translation coverage." },
  { title: "Team", url: "https://nikobot.cc/team", summary: "The owners, developers, moderators, support staff and creatives behind Niko." },
  { title: "Global economy leaderboard", url: "https://nikobot.cc/leaderboard", summary: "Niko's global economy standings, ranked by net worth." },
  { title: "Server leaderboard", url: "https://nikobot.cc/levels", summary: "Live leveling standings for a single Discord server." },
  { title: "Support", url: "https://nikobot.cc/support", summary: "Answers, documentation and the community help routes." },
  { title: "Partnerships", url: "https://nikobot.cc/discord/partnership", summary: "Invite-only partner benefits: priority support, 25% off Premium, a support-server ad, and a custom partner landing link." },
  { title: "Privacy policy", url: "https://nikobot.cc/privacy.md", summary: "What Niko stores and how it is used." },
  { title: "Terms of service", url: "https://nikobot.cc/terms.md", summary: "The terms that apply when a server uses Niko." },
  { title: "Data removal", url: "https://nikobot.cc/data-removal.md", summary: "Request deletion of account data or a server, and the policy that protects moderation records." },
  { title: "Community policy", url: "https://nikobot.cc/community.md", summary: "The expectations for every server using Niko." },
];

// The documentation categories, in the same order the docs center shows them.
// The label is the only part of a category that /llms.txt needs.
export const LLMS_DOC_GROUPS: { id: string; label: string }[] = [
  { id: "getting-started", label: "Getting Started" },
  { id: "setup", label: "Setup" },
  { id: "economy", label: "Economy" },
  { id: "leveling", label: "Leveling" },
  { id: "moderation", label: "Moderation" },
  { id: "automod", label: "AutoMod" },
  { id: "logging", label: "Logging" },
  { id: "social", label: "Social" },
  { id: "utility", label: "Utility" },
  { id: "voice", label: "Voice" },
  { id: "ai", label: "AI" },
  { id: "dashboard", label: "Dashboard" },
  { id: "developers", label: "Developers" },
  { id: "tips", label: "Tips" },
];
