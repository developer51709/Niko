import type { ReactNode } from "react";
import { Icon } from "../Icon";
import { SectionTitle } from "../dashboard/SectionTitle";
import { Switch } from "../dashboard/Switch";
import type { DeveloperAnalytics } from "../../types";
import { formatNumber } from "../../utils/format";

const WINDOWS = [7, 14, 30] as const;

function dayLabel(date: string) {
  return new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" }).format(
    new Date(`${date}T12:00:00`),
  );
}

function hourLabel(hour: number) {
  return `${String(hour).padStart(2, "0")}:00`;
}

function percentLabel(value: number | null) {
  if (value === null) return "No earlier window";
  const rounded = Math.round(value * 10) / 10;
  return `${rounded > 0 ? "+" : ""}${rounded}% vs the window before`;
}

function share(part: number, total: number) {
  return total ? Math.round((part / total) * 100) : 0;
}

/**
 * The volume chart: one bar per day of the window, with the error share drawn
 * in a second colour on the same bar. It is SVG so the whole window is one
 * picture that scales to the panel width, and each bar carries its own title
 * for a reader who hovers before the labels are legible.
 */
function DailyChart({ data }: { data: DeveloperAnalytics }) {
  const days = data.daily;
  const max = Math.max(1, ...days.map((day) => day.requests));
  const width = 640;
  const height = 210;
  const top = 14;
  const bottom = 170;
  const left = 30;
  const right = 632;
  const slot = (right - left) / Math.max(1, days.length);
  const barWidth = Math.max(4, Math.min(26, slot - 8));
  const y = (value: number) => bottom - (value / max) * (bottom - top);
  const ticks = [0, 0.5, 1].map((fraction) => ({
    value: Math.round(max * fraction),
    y: bottom - fraction * (bottom - top),
  }));

  return (
    <svg
      className="developer-usage-chart"
      viewBox={`0 0 ${width} ${height}`}
      role="img"
      aria-label={`Requests per day over the last ${days.length} days`}
    >
      {ticks.map((tick) => (
        <g key={tick.value}>
          <line x1={left} x2={right} y1={tick.y} y2={tick.y} className="developer-usage-gridline" />
          <text x={left - 6} y={tick.y + 3} textAnchor="end" className="developer-usage-axis">
            {formatNumber(tick.value)}
          </text>
        </g>
      ))}
      {days.map((day, index) => {
        const x = left + index * slot + (slot - barWidth) / 2;
        const errors = y(day.errors);
        const total = y(day.requests);
        return (
          <g key={day.date}>
            <title>
              {`${dayLabel(day.date)}: ${day.requests} request${day.requests === 1 ? "" : "s"}, ${day.errors} error${day.errors === 1 ? "" : "s"}`}
            </title>
            <rect
              x={x}
              y={total}
              width={barWidth}
              height={Math.max(0, bottom - total)}
              rx={3}
              className="developer-usage-bar"
            />
            {day.errors > 0 ? (
              <rect
                x={x}
                y={errors}
                width={barWidth}
                height={Math.max(1, total - errors)}
                rx={3}
                className="developer-usage-bar is-error"
              />
            ) : null}
            {days.length <= 14 || index % 2 === 0 ? (
              <text x={x + barWidth / 2} y={bottom + 20} textAnchor="middle" className="developer-usage-axis">
                {dayLabel(day.date)}
              </text>
            ) : null}
          </g>
        );
      })}
    </svg>
  );
}

/** The hour-of-day picture: where in the day the traffic lands, peak marked. */
function HourlyChart({ data }: { data: DeveloperAnalytics }) {
  const slots = data.hourly;
  const max = Math.max(1, ...slots.map((slot) => slot.requests));
  const width = 640;
  const height = 170;
  const top = 12;
  const bottom = 132;
  const left = 6;
  const right = 634;
  const slotWidth = (right - left) / slots.length;
  const barWidth = Math.max(3, slotWidth - 5);
  const y = (value: number) => bottom - (value / max) * (bottom - top);

  return (
    <svg
      className="developer-usage-chart"
      viewBox={`0 0 ${width} ${height}`}
      role="img"
      aria-label="Requests by hour of the day, in UTC"
    >
      <line x1={left} x2={right} y1={bottom} y2={bottom} className="developer-usage-gridline" />
      {slots.map((slot) => {
        const x = left + slot.hour * slotWidth + (slotWidth - barWidth) / 2;
        const isPeak = data.peak.hour === slot.hour && slot.requests > 0;
        return (
          <g key={slot.hour}>
            <title>{`${hourLabel(slot.hour)}–${hourLabel((slot.hour + 1) % 24)}: ${slot.requests} request${slot.requests === 1 ? "" : "s"}`}</title>
            <rect
              x={x}
              y={y(slot.requests)}
              width={barWidth}
              height={Math.max(slot.requests ? 2 : 0, bottom - y(slot.requests))}
              rx={2}
              className={`developer-usage-bar${isPeak ? " is-peak" : ""}`}
            />
            {slot.hour % 6 === 0 ? (
              <text x={x + barWidth / 2} y={bottom + 20} textAnchor="middle" className="developer-usage-axis">
                {hourLabel(slot.hour)}
              </text>
            ) : null}
          </g>
        );
      })}
    </svg>
  );
}

function Legend({ items }: { items: { label: string; value: string; tone?: string }[] }) {
  return (
    <div className="developer-usage-legend">
      {items.map((item) => (
        <div key={item.label}>
          <span className={`developer-usage-dot${item.tone ? ` is-${item.tone}` : ""}`} aria-hidden="true" />
          <span>{item.label}</span>
          <strong>{item.value}</strong>
        </div>
      ))}
    </div>
  );
}

function BarRow({ label, count, total, detail }: { label: ReactNode; count: number; total: number; detail: string }) {
  return (
    <div className="developer-analytics-row">
      <code>{label}</code>
      <span className="developer-analytics-bar" aria-hidden="true">
        <i style={{ width: `${share(count, total)}%` }} />
      </span>
      <span className="developer-analytics-value">{detail}</span>
    </div>
  );
}

/**
 * The overview's analytics: request volume, the busiest day and hour, status
 * split, top endpoints, and traffic per key. All of it comes from one payload
 * so every figure on the page describes the same window.
 */
export function DeveloperUsageAnalytics({
  data,
  loading,
  error,
  windowDays,
  onWindowChange,
  isOwner,
  allDevelopers,
  onAllDevelopersChange,
  onRefresh,
  refreshing,
}: {
  data: DeveloperAnalytics | null;
  loading: boolean;
  error: string;
  windowDays: number;
  onWindowChange: (days: number) => void;
  isOwner: boolean;
  allDevelopers: boolean;
  onAllDevelopersChange: (value: boolean) => void;
  onRefresh?: () => void;
  refreshing?: boolean;
}) {
  const total = data?.totals.requests ?? 0;
  const statuses = data?.statuses ?? { success: 0, client_error: 0, server_error: 0 };

  return (
    <>
      <section className="dash-panel settings-panel developer-usage-panel">
        <SectionTitle
          label="Analytics"
          title="Request traffic"
          detail={`Every keyed request in the last ${windowDays} days, grouped by day and by hour (UTC).`}
          icon="chart"
          action={
            <div className="developer-usage-toolbar">
              {isOwner ? (
                <label className="developer-usage-toggle">
                  <span>All developers</span>
                  <Switch
                    size="sm"
                    checked={allDevelopers}
                    onCheckedChange={onAllDevelopersChange}
                    aria-label="Show analytics for every developer"
                  />
                </label>
              ) : null}
              <div className="developer-usage-window" role="group" aria-label="Analytics window">
                {WINDOWS.map((days) => (
                  <button
                    key={days}
                    type="button"
                    className={`button button-small${days === windowDays ? " button-primary" : " button-muted"}`}
                    onClick={() => onWindowChange(days)}
                    aria-pressed={days === windowDays}
                  >
                    {days}d
                  </button>
                ))}
              </div>
              {onRefresh ? (
                <button
                  type="button"
                  className="button button-small button-muted"
                  onClick={onRefresh}
                  disabled={refreshing}
                  aria-label="Refresh analytics"
                >
                  <Icon name="refresh" /> Refresh
                </button>
              ) : null}
            </div>
          }
        />

        {error ? <div className="notice warning" role="alert">{error}</div> : null}
        {loading && !data ? (
          <div className="empty-state">Loading analytics…</div>
        ) : !data || total === 0 ? (
          <div className="empty-state">
            No keyed requests in this window. Call any v1 endpoint with one of your keys and the figures appear here.
          </div>
        ) : (
          <>
            <div className="developer-usage-head">
              <div>
                <span>Requests</span>
                <strong>{formatNumber(total)}</strong>
                <small>{percentLabel(data.totals.change_percent)}</small>
              </div>
              <div>
                <span>Busiest day</span>
                <strong>{data.peak.day ? dayLabel(data.peak.day) : "—"}</strong>
                <small>{formatNumber(data.peak.day_requests)} requests</small>
              </div>
              <div>
                <span>Peak hour</span>
                <strong>{data.peak.hour === null ? "—" : hourLabel(data.peak.hour)}</strong>
                <small>{formatNumber(data.peak.hour_requests)} requests at that hour</small>
              </div>
            </div>

            <div className="developer-usage-chart-block">
              <h4>Requests per day</h4>
              <DailyChart data={data} />
            </div>

            <div className="developer-usage-chart-block">
              <h4>Peak usage times</h4>
              <HourlyChart data={data} />
            </div>

            <Legend
              items={[
                { label: "Successful", value: formatNumber(statuses.success) },
                { label: "Client errors", value: formatNumber(statuses.client_error), tone: "warn" },
                { label: "Server errors", value: formatNumber(statuses.server_error), tone: "error" },
              ]}
            />
            <div className="developer-usage-split" aria-hidden="true">
              <i style={{ width: `${share(statuses.success, total)}%` }} className="is-success" />
              <i style={{ width: `${share(statuses.client_error, total)}%` }} className="is-warn" />
              <i style={{ width: `${share(statuses.server_error, total)}%` }} className="is-error" />
            </div>
          </>
        )}
      </section>

      {data && total > 0 ? (
        <div className="developer-usage-columns">
          <section className="dash-panel settings-panel">
            <SectionTitle label="Traffic" title="Busiest endpoints" detail="Where this account spends its requests, by count and average latency." icon="terminal" />
            <div className="developer-analytics-list">
              {data.endpoints.map((row) => (
                <BarRow
                  key={`${row.method} ${row.path}`}
                  label={`${row.method} ${row.path}`}
                  count={row.requests}
                  total={total}
                  detail={`${formatNumber(row.requests)} · ${row.average_ms} ms`}
                />
              ))}
            </div>
          </section>

          <section className="dash-panel settings-panel">
            <SectionTitle label="Credentials" title="Traffic per key" detail="Which key carries the traffic, and when it was last used." icon="lock" />
            <div className="developer-analytics-list">
              {data.keys.map((row) => (
                <BarRow
                  key={row.key_id || row.key_prefix}
                  label={`${row.key_name} ${row.key_prefix}…`}
                  count={row.requests}
                  total={total}
                  detail={`${formatNumber(row.requests)} · ${row.errors} err`}
                />
              ))}
            </div>
          </section>
        </div>
      ) : null}
    </>
  );
}
