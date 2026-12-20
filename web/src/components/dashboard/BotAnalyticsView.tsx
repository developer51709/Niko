import { useMemo, useState } from "react";
import { getStaffAnalytics } from "../../api";
import { useLiveResource } from "../../hooks/useLiveResource";
import type { StaffAnalytics } from "../../types";
import { formatNumber } from "../../utils/format";
import { Icon } from "../Icon";
import { LoadingCard } from "../LoadingCard";
import { useStrings } from "../../i18n";
import { TrafficRangeSwitcher } from "./TrafficRangeSwitcher";

/** The API returns the long window; the range picker slices it client-side. */
const RANGES = [7, 30, 90] as const;
const FETCH_DAYS = 90;

// Labels stay catalogue keys and are translated where the mix is rendered.
const KIND_ROWS = [
  { key: "slash", label: "analytics.kindSlash" },
  { key: "prefix", label: "analytics.kindPrefix" },
  { key: "context", label: "analytics.kindContext" },
] as const;

function shareLabel(value: number) {
  return `${Math.round(value * 1000) / 10}%`;
}

function uptimeLabel(seconds: number | null) {
  if (seconds === null) return "—";
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  if (days) return `${days}d ${hours}h`;
  if (hours) return `${hours}h ${minutes}m`;
  return `${minutes}m`;
}

function CommandMix({ byKind }: { byKind: StaffAnalytics["usage"]["by_kind"] }) {
  const { t } = useStrings("dashboard");
  const sum = byKind.slash + byKind.prefix + byKind.context;
  const total = Math.max(1, sum);
  let cursor = 0;
  const stops = KIND_ROWS.map((row) => {
    const start = cursor;
    cursor += byKind[row.key];
    return `var(--mix-${row.key}) ${(start / total) * 100}% ${(cursor / total) * 100}%`;
  }).join(", ");

  return <div className="bot-analytics-mix">
    <div className="bot-analytics-donut" style={{ background: sum ? `conic-gradient(${stops})` : "var(--surface-muted)" }} aria-hidden="true">
      <span><strong>{formatNumber(sum)}</strong><small>{t("analytics.allTimeShort")}</small></span>
    </div>
    <ul className="bot-analytics-legend">
      {KIND_ROWS.map((row) => <li key={row.key}>
        <i style={{ background: `var(--mix-${row.key})` }} />
        <span>{t(row.label)}</span>
        <strong>{formatNumber(byKind[row.key])}</strong>
        <small>{shareLabel((byKind[row.key] || 0) / total)}</small>
      </li>)}
    </ul>
  </div>;
}

export function BotAnalyticsView() {
  const { t } = useStrings("dashboard");
  const [range, setRange] = useState<number>(FETCH_DAYS);
  const { data, loading, error, stale, syncedAt, refresh } = useLiveResource<StaffAnalytics>(
    "staff-analytics",
    () => getStaffAnalytics(FETCH_DAYS),
    { intervalMs: 15_000, fallbackError: t("analytics.unavailable") },
  );

  const days = useMemo(() => (data ? data.usage.days.slice(-range) : []), [data, range]);
  if (loading && !data) {
    return <LoadingCard message={t("analytics.loading")} />;
  }
  if (!data) {
    return <div className="bot-analytics bot-analytics-state">
      <Icon name="alert" />
      <p>{error || t("analytics.unavailable")}</p>
      <button type="button" className="button button-muted" onClick={refresh}>{t("analytics.retry")}</button>
    </div>;
  }

  const { bot, usage, languages, economy, growth } = data;
  const supportedShare = languages.guilds
    ? languages.languages.filter((row) => row.supported).reduce((sum, row) => sum + row.guilds, 0) / languages.guilds
    : 0;
  const topLanguages = languages.languages.slice(0, 8);
  const maxGuilds = Math.max(1, ...topLanguages.map((row) => row.guilds));
  const maxCommand = Math.max(1, ...usage.top_commands.map((row) => row.count));
  const maxJob = Math.max(1, ...(economy?.top_jobs.map((row) => row.count) ?? [1]));
  const growthStart = growth[0];
  const growthNow = growth[growth.length - 1];
  const guildDelta = growth.length > 1 && growthStart && growthNow ? growthNow.guilds - growthStart.guilds : null;

  return <div className="bot-analytics">
    <header className="bot-analytics-heading">
      <div>
        <span className="panel-kicker">{t("analytics.kicker")}</span>
        <h2>{t("analytics.title")}</h2>
        <p>{t("analytics.text")}</p>
      </div>
      <div className="bot-analytics-live">
        <span className={`bot-analytics-live-dot${bot.online ? " is-online" : ""}`} />
        <div>
          <strong>{t(bot.online ? "analytics.live" : "analytics.snapshot")}</strong>
          <small>{stale ? t("analytics.refreshFailed") : syncedAt ? t("analytics.updated", { time: new Date(syncedAt).toLocaleTimeString() }) : t("analytics.waiting")}</small>
        </div>
        <button type="button" className="button button-muted button-small" onClick={refresh}><Icon name="spark" />{t("analytics.refresh")}</button>
      </div>
    </header>

    <div className="bot-analytics-kpis">
      <article className="bot-analytics-kpi">
        <span>{t("analytics.guilds")}</span><strong>{formatNumber(bot.guilds)}</strong>
        <small>{t(bot.online ? "analytics.connectedNow" : "analytics.startupSnapshot")}{guildDelta !== null ? t("analytics.guildDelta", { delta: `${guildDelta > 0 ? "+" : ""}${guildDelta}` }) : ""}</small>
      </article>
      <article className="bot-analytics-kpi">
        <span>{t("stats.members")}</span><strong>{formatNumber(bot.members)}</strong>
        <small>{t("analytics.acrossGuilds")}</small>
      </article>
      <article className="bot-analytics-kpi">
        <span>{t("analytics.commandsToday")}</span><strong>{formatNumber(usage.today.total)}</strong>
        <small>{t("analytics.todayDetail", { guilds: formatNumber(usage.today.guilds), slash: formatNumber(usage.today.slash) })}</small>
      </article>
      <article className="bot-analytics-kpi">
        <span>{t("analytics.last7Days")}</span><strong>{formatNumber(usage.totals.last_7_days)}</strong>
        <small>{t("analytics.inLast30", { count: formatNumber(usage.totals.last_30_days) })}</small>
      </article>
      <article className="bot-analytics-kpi">
        <span>{t("analytics.allTimeCommands")}</span>        <strong>{formatNumber(usage.totals.lifetime)}</strong>
        <small>{t("analytics.sinceEnabled")}</small>
      </article>
      <article className="bot-analytics-kpi">
        <span>{t("analytics.gatewayLatency")}</span><strong>{bot.latency_ms === null ? "—" : `${bot.latency_ms} ms`}</strong>
        <small>{bot.shard_count ? t(bot.shard_count === 1 ? "analytics.shardOne" : "analytics.shardMany", { count: bot.shard_count }) : t("analytics.singleConnection")}</small>
      </article>
      <article className="bot-analytics-kpi">
        <span>{t("analytics.uptime")}</span><strong>{uptimeLabel(bot.uptime_seconds)}</strong>
        <small>{t("analytics.sinceStart")}</small>
      </article>
      <article className="bot-analytics-kpi">
        <span>{t("analytics.economyProfiles")}</span><strong>{economy ? formatNumber(economy.profiles) : "—"}</strong>
        <small>{economy ? t("analytics.coinsInWallets", { count: formatNumber(economy.circulating) }) : t("analytics.economyUnavailable")}</small>
      </article>
    </div>

    <div className="bot-analytics-grid">
      <section className="bot-analytics-card is-wide">
        <div className="bot-analytics-card-heading">
          <div><span className="panel-kicker">{t("analytics.trafficKicker")}</span><h3>{t("analytics.trafficTitle")}</h3></div>
          <Icon name="chart" />
        </div>
        <TrafficRangeSwitcher days={days} rangeDays={range} ranges={RANGES} onRangeChange={setRange} />
      </section>

      <section className="bot-analytics-card">
        <div className="bot-analytics-card-heading">
          <div><span className="panel-kicker">{t("analytics.mixKicker")}</span><h3>{t("analytics.mixTitle")}</h3></div>
        </div>
        <CommandMix byKind={usage.by_kind} />
      </section>

      <section className="bot-analytics-card">
        <div className="bot-analytics-card-heading">
          <div><span className="panel-kicker">{t("analytics.allTimeKicker")}</span><h3>{t("analytics.topCommands")}</h3></div>
          <span className="bot-analytics-card-tag">{usage.top_commands.length}</span>
        </div>
        {usage.top_commands.length === 0
          ? <p className="bot-analytics-empty">{t("analytics.noCommands")}</p>
          : <ol className="bot-analytics-bars">
            {usage.top_commands.map((row, index) => <li key={row.name}>
              <span className="bot-analytics-bar-rank">{index + 1}</span>
              <div className="bot-analytics-bar-body">
                <div className="bot-analytics-bar-head"><strong>/{row.name}</strong><span>{formatNumber(row.count)}</span></div>
                <div className="bot-analytics-bar"><i style={{ width: `${(row.count / maxCommand) * 100}%` }} /></div>
              </div>
              <span className="bot-analytics-bar-meta">{row.category} · {shareLabel(row.share)}</span>
            </li>)}
          </ol>}
      </section>

      <section className="bot-analytics-card">
        <div className="bot-analytics-card-heading">
          <div><span className="panel-kicker">{t("analytics.languageKicker")}</span><h3>{t("analytics.languageTitle")}</h3></div>
          <span className="bot-analytics-card-tag is-accent">{t("analytics.liveShare", { share: shareLabel(supportedShare) })}</span>
        </div>
        {topLanguages.length === 0
          ? <p className="bot-analytics-empty">{t("analytics.noLanguages")}</p>
          : <div className="bot-analytics-languages">
            {topLanguages.map((row) => <div className="bot-analytics-language" key={row.code}>
              <div className="bot-analytics-language-head">
                <strong>{row.label}</strong>
                <code>{row.code.toUpperCase()}</code>
                <span className={`bot-analytics-pill${row.supported ? " is-supported" : ""}`}>{t(row.supported ? "analytics.live" : "analytics.rolloutNext")}</span>
              </div>
              <div className="bot-analytics-bar"><i style={{ width: `${(row.guilds / maxGuilds) * 100}%` }} /></div>
              <small>{t("analytics.languageCounts", { guilds: formatNumber(row.guilds), members: formatNumber(row.members) })}</small>
            </div>)}
          </div>}
        {usage.by_language.length > 0 && <p className="bot-analytics-note">
          {t("analytics.byLanguage")} {usage.by_language.slice(0, 3).map((row) => `${row.code.toUpperCase()} ${shareLabel(row.share)}`).join(" · ")}
        </p>}
      </section>

      <section className="bot-analytics-card">
        <div className="bot-analytics-card-heading">
          <div><span className="panel-kicker">{t("analytics.economyKicker")}</span><h3>{t("analytics.economyTitle")}</h3></div>
          <Icon name="guild_economy" />
        </div>
        {!economy
          ? <p className="bot-analytics-empty">{t("analytics.economyReconnecting")}</p>
          : <>
            <div className="bot-analytics-stats">
              <div><span>{t("analytics.inWallets")}</span><strong>{formatNumber(economy.circulating)}</strong></div>
              <div><span>{t("analytics.inBanks")}</span><strong>{formatNumber(economy.banked)}</strong></div>
              <div><span>{t("analytics.medianWorth")}</span><strong>{formatNumber(economy.median)}</strong></div>
              <div><span>{t("analytics.averageWorth")}</span><strong>{formatNumber(economy.average)}</strong></div>
              <div><span>{t("analytics.averageLevel")}</span><strong>{economy.average_level}</strong></div>
              <div><span>{t("analytics.dailyStreaks")}</span><strong>{formatNumber(economy.active_streaks)}</strong></div>
            </div>
            <span className="bot-analytics-subheading">{t("analytics.topJobs")}</span>
            {economy.top_jobs.length === 0
              ? <p className="bot-analytics-empty">{t("analytics.noJobs")}</p>
              : <div className="bot-analytics-jobs">
                {economy.top_jobs.map((job) => <div className="bot-analytics-job" key={job.id}>
                  <span className="bot-analytics-job-name">{job.emoji} {job.name}</span>
                  <div className="bot-analytics-bar"><i style={{ width: `${(job.count / maxJob) * 100}%` }} /></div>
                  <small>{formatNumber(job.count)} · {shareLabel(job.share)}</small>
                </div>)}
              </div>}
          </>}
      </section>
    </div>
  </div>;
}
