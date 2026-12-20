import { useCallback, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type ReactNode } from "react";
import { motion, useReducedMotion } from "motion/react";
import { Activity, BarChart3, Hash, Users } from "lucide-react";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  LabelList,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
  type DotItemDotProps,
} from "recharts";
import Tabs, { type TabItem } from "../ui/tabs";
import type { ServerStats } from "../../types";
import { formatNumber } from "../../utils/format";
import { useFreshSignal } from "../../hooks/useLiveSync";
import { useCountUp } from "../../hooks/useCountUp";
import { type Translate, useStrings } from "../../i18n";

type Props = { stats: ServerStats };

function dayLabel(date: string) {
  return new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" }).format(new Date(`${date}T12:00:00`));
}

function axisTick(value: number) {
  if (value < 1000) return String(value);
  const compact = value / 1000;
  return `${Number.isInteger(compact) ? compact : compact.toFixed(1)}k`;
}

function reportingWindow(activity: ServerStats["activity"], t: Translate) {
  if (!activity.length) return t("stats.noDates");
  const start = dayLabel(activity[0].date);
  const end = dayLabel(activity[activity.length - 1].date);
  return start === end ? start : `${start} – ${end}`;
}

/** The comparison window: the last week against the week before it. */
const TREND_DAYS = 7;

type Trend = { direction: "up" | "down" | "flat"; text: string };

/**
 * Speak the change as a sentence rather than a raw number, so a tile still
 * reads correctly when the previous week was empty (there is no percentage
 * change from zero) or when the totals did not move at all.
 */
function trendOf(current: number, previous: number, t: Translate): Trend {
  if (!previous) {
    return current
      ? { direction: "up", text: t("stats.trendNew") }
      : { direction: "flat", text: t("stats.trendIdle") };
  }
  const change = Math.round(((current - previous) / previous) * 100);
  if (!change) return { direction: "flat", text: t("stats.trendLevel") };
  return { direction: change > 0 ? "up" : "down", text: t(change > 0 ? "stats.trendUp" : "stats.trendDown", { percent: Math.abs(change) }) };
}

/** Week-over-week movement for the three tiles fed by daily activity. */
function weeklyTrend(activity: ServerStats["activity"], t: Translate) {
  const count = (rows: typeof activity, key: "messages" | "joins" | "leaves") =>
    rows.reduce((sum, row) => sum + row[key], 0);
  const current = activity.slice(-TREND_DAYS);
  const previous = activity.slice(-TREND_DAYS * 2, -TREND_DAYS);
  return {
    messages: trendOf(count(current, "messages"), count(previous, "messages"), t),
    joins: trendOf(count(current, "joins"), count(previous, "joins"), t),
    net: trendOf(
      count(current, "joins") - count(current, "leaves"),
      count(previous, "joins") - count(previous, "leaves"),
      t,
    ),
  };
}

/**
 * The one day a chart is inspecting. Touch screens have no hover state, so a
 * tap (or a drag across the plot) selects a day and its readout stays visible;
 * mouse users still get the hover tooltip, and the arrow keys walk the range
 * for keyboards.
 */
function useDayScrub(count: number) {
  const [selected, setSelected] = useState<number | null>(null);
  const select = useCallback((index: number) => {
    if (!count) return;
    setSelected(Math.min(count - 1, Math.max(0, Math.round(index))));
  }, [count]);
  const move = useCallback((delta: number) => {
    setSelected((current) => {
      if (!count) return null;
      if (current === null) return delta > 0 ? 0 : count - 1;
      return Math.min(count - 1, Math.max(0, current + delta));
    });
  }, [count]);
  const clear = useCallback(() => setSelected(null), []);
  return { selected, select, move, clear };
}

function capturePointer(event: { currentTarget: Element; pointerId: number }) {
  // A pointer that already ended (or a synthetic test event) has nothing to
  // capture, and capturing is only an optimisation for drag scrubbing.
  try {
    event.currentTarget.setPointerCapture(event.pointerId);
  } catch {
    /* no active pointer to capture */
  }
}

function handleDayKeyDown(event: ReactKeyboardEvent<HTMLElement>, move: (delta: number) => void) {
  const delta = event.key === "ArrowRight" || event.key === "ArrowDown" ? 1
    : event.key === "ArrowLeft" || event.key === "ArrowUp" ? -1
      : 0;
  if (!delta) return;
  event.preventDefault();
  move(delta);
}

function indexFromPointer(box: DOMRect, clientX: number, left: number, right: number, count: number) {
  if (!box.width || !count) return 0;
  const usable = Math.max(1, box.width - left - right);
  const ratio = Math.min(1, Math.max(0, (clientX - box.left - left) / usable));
  return ratio * Math.max(0, count - 1);
}

type MessagePoint = {
  date: string;
  label: string;
  messages: number;
};

type MemberPoint = {
  date: string;
  label: string;
  joins: number;
  leaves: number;
};

type LayoutPoint = {
  label: string;
  value: number;
  color: string;
};

function MessageTooltip({ active, payload, t }: {
  active?: boolean;
  payload?: readonly { value?: number | string; payload?: MessagePoint }[];
  t: Translate;
}) {
  const point = payload?.[0]?.payload;
  if (!active || !point) return null;
  return <div className="server-chart-tooltip">
    <strong>{dayLabel(point.date)}</strong>
    <span>{t("stats.messageCount", { count: formatNumber(point.messages) })}</span>
  </div>;
}

function MemberTooltip({ active, payload, t }: {
  active?: boolean;
  payload?: readonly { payload?: MemberPoint }[];
  t: Translate;
}) {
  const point = payload?.[0]?.payload;
  if (!active || !point) return null;
  return <div className="server-chart-tooltip">
    <strong>{dayLabel(point.date)}</strong>
    <div className="server-tooltip-row"><span><i className="join-key" />{t("stats.joined")}</span><b>{formatNumber(point.joins)}</b></div>
    <div className="server-tooltip-row"><span><i className="leave-key" />{t("stats.left")}</span><b>{formatNumber(point.leaves)}</b></div>
  </div>;
}

function LayoutTooltip({ active, payload }: {
  active?: boolean;
  payload?: readonly { payload?: LayoutPoint }[];
}) {
  const point = payload?.[0]?.payload;
  if (!active || !point) return null;
  return <div className="server-chart-tooltip">
    <strong>{point.label}</strong>
    <span>{formatNumber(point.value)}</span>
  </div>;
}

function MessageChart({ stats }: Props) {
  const { t } = useStrings("dashboard");
  const reduceMotion = useReducedMotion();
  const points = useMemo<MessagePoint[]>(() => stats.activity.map((day) => ({
    date: day.date,
    label: dayLabel(day.date),
    messages: day.messages,
  })), [stats.activity]);
  const total = points.reduce((sum, point) => sum + point.messages, 0);
  const busiest = points.reduce((best, point) => point.messages > best.messages ? point : best, points[0] || { date: "", label: "", messages: 0 });
  const chartRef = useRef<HTMLDivElement>(null);
  const { selected, select, move, clear } = useDayScrub(points.length);
  const selectedDay = selected === null ? null : points[selected] || null;
  const pick = (clientX: number) => {
    const box = chartRef.current?.getBoundingClientRect();
    if (box) select(indexFromPointer(box, clientX, 42, 10, points.length));
  };

  return <div className="server-chart-wrap">
    <div className="server-chart-heading">
      <div><span>{t("stats.messagesAcrossPeriod")}</span><strong>{formatNumber(total)}</strong></div>
      <small>{reportingWindow(stats.activity, t)}</small>
    </div>
    <div className="server-chart-insights">
      <span>{t("stats.dailyAverage")} <strong>{formatNumber(points.length ? Math.round(total / points.length) : 0)}</strong></span>
      <span>{t("stats.busiestDay")} <strong>{busiest.date ? `${formatNumber(busiest.messages)} · ${dayLabel(busiest.date)}` : t("stats.noData")}</strong></span>
    </div>
    {total > 0 ? <>
      <div className={`server-chart-readout${selectedDay ? " is-active" : ""}`} aria-live="polite" aria-atomic="true">
        {selectedDay
          ? <><strong>{dayLabel(selectedDay.date)}</strong><span>{t("stats.messageCount", { count: formatNumber(selectedDay.messages) })}</span></>
          : <span>{t("stats.tapForCounts")}</span>}
      </div>
      <div
        ref={chartRef}
        className="server-chart-interactive"
        role="group"
        tabIndex={0}
        aria-label={t("stats.messageChartAria")}
        onKeyDown={(event) => handleDayKeyDown(event, move)}
        onPointerDown={(event) => { capturePointer(event); pick(event.clientX); }}
        onPointerMove={(event) => { if (event.pointerType === "mouse" || event.buttons) pick(event.clientX); }}
        onPointerLeave={(event) => { if (event.pointerType === "mouse" && !event.buttons) clear(); }}
      >
        <ResponsiveContainer width="100%" height={168}>
          <AreaChart
            accessibilityLayer={false}
            data={points}
            margin={{ top: 10, right: 10, left: 0, bottom: 0 }}
          >
            <defs>
              <linearGradient id="server-message-fill" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="var(--accent)" stopOpacity={0.34} />
                <stop offset="100%" stopColor="var(--accent)" stopOpacity={0.02} />
              </linearGradient>
            </defs>
            <CartesianGrid vertical={false} stroke="var(--line-soft)" strokeDasharray="3 5" />
            <XAxis
              dataKey="label"
              tickLine={false}
              axisLine={false}
              tickMargin={8}
              minTickGap={14}
              interval="preserveStartEnd"
              tick={{ fill: "var(--dim)", fontSize: 9 }}
            />
            <YAxis
              width={40}
              tickLine={false}
              axisLine={false}
              tickMargin={6}
              allowDecimals={false}
              tickFormatter={(value) => axisTick(Number(value))}
              tick={{ fill: "var(--dim)", fontSize: 9 }}
            />
            <Tooltip
              cursor={{ stroke: "var(--line)", strokeDasharray: "3 3" }}
              wrapperStyle={{ outline: "none" }}
              content={<MessageTooltip t={t} />}
            />
            {selectedDay && <ReferenceLine
              x={selectedDay.label}
              className="server-chart-guide"
              stroke="var(--accent)"
              strokeDasharray="3 3"
              strokeOpacity={0.45}
            />}
            <Area
              type="monotone"
              dataKey="messages"
              stroke="var(--accent)"
              strokeWidth={2.5}
              fill="url(#server-message-fill)"
              activeDot={false}
              isAnimationActive={!reduceMotion}
              animationDuration={650}
              animationEasing="ease-out"
              dot={(props: DotItemDotProps) => {
                const active = props.index === selected;
                return <circle
                  cx={props.cx}
                  cy={props.cy}
                  r={active ? 4.5 : 2.6}
                  className={`server-chart-point${active ? " is-selected" : ""}`}
                />;
              }}
            />
          </AreaChart>
        </ResponsiveContainer>
      </div>
    </> : <div className="server-chart-empty">{t("stats.noMessages")}</div>}
  </div>;
}

function MemberChart({ stats }: Props) {
  const { t } = useStrings("dashboard");
  const reduceMotion = useReducedMotion();
  const points = useMemo<MemberPoint[]>(() => stats.activity.map((day) => ({
    date: day.date,
    label: dayLabel(day.date),
    joins: day.joins,
    leaves: day.leaves,
  })), [stats.activity]);
  const joined = points.reduce((sum, point) => sum + point.joins, 0);
  const left = points.reduce((sum, point) => sum + point.leaves, 0);
  const net = joined - left;
  const busiestJoin = points.reduce((best, point) => point.joins > best.joins ? point : best, points[0] || { date: "", label: "", joins: 0, leaves: 0 });
  const chartRef = useRef<HTMLDivElement>(null);
  const { selected, select, move, clear } = useDayScrub(points.length);
  const selectedDay = selected === null ? null : points[selected] || null;
  const pick = (clientX: number) => {
    const box = chartRef.current?.getBoundingClientRect();
    if (box) select(indexFromPointer(box, clientX, 34, 6, points.length));
  };

  return <div className="server-chart-wrap">
    <div className="server-chart-heading">
      <div><span>{t("stats.memberMovement")}</span><strong>{net > 0 ? "+" : ""}{formatNumber(net)} {t("stats.netMembers")}</strong></div>
      <small>{reportingWindow(stats.activity, t)}</small>
    </div>
    <p className="server-chart-description">{t("stats.memberChartDescription")}</p>
    {(joined || left) ? <>
      <div className="server-chart-insights">
        <span>{t("stats.dailyAverage")} <strong>{net > 0 ? "+" : ""}{formatNumber(points.length ? Math.round(net / points.length) : 0)}</strong></span>
        <span>{t("stats.mostJoins")} <strong>{formatNumber(busiestJoin.joins)} · {dayLabel(busiestJoin.date)}</strong></span>
      </div>
      <div className={`server-chart-readout${selectedDay ? " is-active" : ""}`} aria-live="polite" aria-atomic="true">
        {selectedDay
          ? <><strong>{dayLabel(selectedDay.date)}</strong><span>{t("stats.joinedCount", { count: formatNumber(selectedDay.joins) })}</span><span>{t("stats.leftCount", { count: formatNumber(selectedDay.leaves) })}</span></>
          : <span>{t("stats.tapForCounts")}</span>}
      </div>
      <div
        ref={chartRef}
        className="server-member-chart"
        role="group"
        tabIndex={0}
        aria-label={t("stats.memberChartAria")}
        onKeyDown={(event) => handleDayKeyDown(event, move)}
        onPointerDown={(event) => { capturePointer(event); pick(event.clientX); }}
        onPointerMove={(event) => { if (event.pointerType === "mouse" || event.buttons) pick(event.clientX); }}
        onPointerLeave={(event) => { if (event.pointerType === "mouse" && !event.buttons) clear(); }}
      >
        <ResponsiveContainer width="100%" height={168}>
          <BarChart
            accessibilityLayer={false}
            data={points}
            margin={{ top: 10, right: 6, left: 0, bottom: 0 }}
            barGap={2}
            barCategoryGap="22%"
          >
            <CartesianGrid vertical={false} stroke="var(--line-soft)" strokeDasharray="3 5" />
            <XAxis
              dataKey="label"
              tickLine={false}
              axisLine={false}
              tickMargin={8}
              minTickGap={14}
              interval="preserveStartEnd"
              tick={{ fill: "var(--dim)", fontSize: 9 }}
            />
            <YAxis
              width={30}
              tickLine={false}
              axisLine={false}
              tickMargin={6}
              allowDecimals={false}
              tickFormatter={(value) => axisTick(Number(value))}
              tick={{ fill: "var(--dim)", fontSize: 9 }}
            />
            <Tooltip
              cursor={{ fill: "rgba(255, 255, 255, .04)" }}
              wrapperStyle={{ outline: "none" }}
              content={<MemberTooltip t={t} />}
            />
            {selectedDay && <ReferenceLine
              x={selectedDay.label}
              className="server-chart-guide"
              stroke="var(--accent)"
              strokeDasharray="3 3"
              strokeOpacity={0.45}
            />}
            <Bar
              dataKey="joins"
              radius={[4, 4, 0, 0]}
              maxBarSize={18}
              isAnimationActive={!reduceMotion}
              animationDuration={650}
              animationEasing="ease-out"
            >
              {points.map((point, index) => <Cell
                key={point.date}
                fill="var(--sage)"
                fillOpacity={selected === null || selected === index ? 1 : 0.35}
              />)}
            </Bar>
            <Bar
              dataKey="leaves"
              radius={[4, 4, 0, 0]}
              maxBarSize={18}
              isAnimationActive={!reduceMotion}
              animationDuration={650}
              animationEasing="ease-out"
            >
              {points.map((point, index) => <Cell
                key={point.date}
                fill="var(--accent)"
                fillOpacity={selected === null || selected === index ? 0.82 : 0.25}
              />)}
            </Bar>
          </BarChart>
        </ResponsiveContainer>
      </div>
      <div className="server-chart-legend">
        <span><i className="join-key" /> {t("stats.joined")} <b>{formatNumber(joined)}</b></span>
        <span><i className="leave-key" /> {t("stats.left")} <b>{formatNumber(left)}</b></span>
      </div>
    </> : <div className="server-chart-empty">{t("stats.noMembers")}</div>}
  </div>;
}

function serverAge(createdAt: string | null, t: Translate) {
  if (!createdAt) return t("stats.ageUnknown");
  const days = Math.max(0, Math.floor((Date.now() - new Date(createdAt).getTime()) / 86_400_000));
  if (days >= 730) return t("stats.ageYears", { count: Math.floor(days / 365) });
  if (days >= 60) return t("stats.ageMonths", { count: Math.floor(days / 30) });
  return t("stats.ageDays", { count: days });
}

function LayoutChart({ stats }: Props) {
  const { t } = useStrings("dashboard");
  const reduceMotion = useReducedMotion();
  const displayTotal = useCountUp(stats.member_count, !reduceMotion);
  const items: LayoutPoint[] = [
    { label: t("stats.members"), value: stats.member_count, color: "var(--accent)" },
    { label: t("stats.channels"), value: stats.channel_count, color: "var(--sage)" },
    { label: t("stats.roles"), value: stats.role_count, color: "#b58a68" },
  ];
  const max = Math.max(...items.map((item) => item.value), 1);

  return <div className="server-layout-chart">
    <div className="server-layout-total">
      <span>{t("stats.communitySize")}</span>
      <motion.strong
        key={stats.member_count}
        initial={reduceMotion ? false : { opacity: 0.65, y: 4 }}
        animate={{ opacity: 1, y: 0 }}
        transition={reduceMotion ? { duration: 0 } : { duration: 0.28, ease: "easeOut" }}
      >{formatNumber(displayTotal)}</motion.strong>
      <small>{t("stats.membersCurrently")}</small>
      <small>{serverAge(stats.created_at, t)}</small>
    </div>
    <div className="server-layout-bars">
      <p className="server-chart-description">{t("stats.barScaleNote")}</p>
      <div className="server-layout-plot">
        <ResponsiveContainer width="100%" height={132}>
          <BarChart
            accessibilityLayer={false}
            layout="vertical"
            data={items}
            margin={{ top: 0, right: 48, bottom: 0, left: 0 }}
          >
            <XAxis type="number" hide domain={[0, max]} />
            <YAxis
              type="category"
              dataKey="label"
              width={82}
              tickLine={false}
              axisLine={false}
              tick={{ fill: "var(--muted)", fontSize: 10 }}
            />
            <Tooltip
              cursor={false}
              wrapperStyle={{ outline: "none" }}
              content={<LayoutTooltip />}
            />
            <Bar
              dataKey="value"
              radius={[0, 4, 4, 0]}
              barSize={16}
              background={{ fill: "rgba(255, 255, 255, .045)", radius: 4 }}
              isAnimationActive={!reduceMotion}
              animationDuration={650}
              animationEasing="ease-out"
            >
              {items.map((item) => <Cell key={item.label} fill={item.color} />)}
              <LabelList
                dataKey="value"
                position="right"
                formatter={(value) => formatNumber(Number(value))}
                fill="var(--ink)"
                fontSize={10}
              />
            </Bar>
          </BarChart>
        </ResponsiveContainer>
      </div>
    </div>
  </div>;
}

/**
 * One metric tile. A live refresh counts the number up to its new value and
 * eases the tile into place, so movement is felt rather than just repainted.
 */
function LiveMetric({ icon, label, value, note, signed = false, trend, index }: {
  icon: ReactNode;
  label: string;
  value: number;
  note: string;
  signed?: boolean;
  trend?: Trend;
  index: number;
}) {
  const reduceMotion = useReducedMotion();
  const display = useCountUp(value, !reduceMotion);
  const fresh = useFreshSignal(String(value), 1_400) && !reduceMotion;
  return <motion.div
    className={fresh ? "is-fresh" : undefined}
    initial={reduceMotion ? false : { opacity: 0, y: 10 }}
    animate={{ opacity: 1, y: 0 }}
    transition={reduceMotion ? { duration: 0 } : { type: "spring", stiffness: 340, damping: 30, delay: index * 0.045 }}
    whileHover={reduceMotion ? undefined : { y: -2 }}
  >
    <span className="server-metric-icon">{icon}</span>
    <span className="server-metric-label">{label}</span>
    <strong>{signed && display > 0 ? "+" : ""}{formatNumber(display)}</strong>
    <small>{note}</small>
    {trend && <em className={`server-metric-trend is-${trend.direction}`}>
      <i aria-hidden="true">{trend.direction === "up" ? "▲" : trend.direction === "down" ? "▼" : "—"}</i>{trend.text}
    </em>}
  </motion.div>;
}

export function ServerStatsCard({ stats }: Props) {
  const { t } = useStrings("dashboard");
  const reduceMotion = useReducedMotion();
  const tabItems = useMemo<TabItem[]>(() => [
    { value: "messages", label: t("stats.tabMessages") },
    { value: "members", label: t("stats.tabMembers") },
    { value: "layout", label: t("stats.tabLayout") },
  ], [t]);
  const [tab, setTab] = useState("messages");
  const totals = useMemo(() => ({
    messages: stats.activity.reduce((sum, day) => sum + day.messages, 0),
    joins: stats.activity.reduce((sum, day) => sum + day.joins, 0),
    leaves: stats.activity.reduce((sum, day) => sum + day.leaves, 0),
  }), [stats.activity]);
  const net = totals.joins - totals.leaves;
  const trend = useMemo(() => weeklyTrend(stats.activity, t), [stats.activity, t]);
  // Only a refresh that actually moved the numbers brightens the chart.
  const chartFresh = useFreshSignal(
    `${totals.messages}|${totals.joins}|${totals.leaves}|${stats.member_count}|${stats.channel_count}|${stats.role_count}`,
    1_200,
  ) && !reduceMotion;
  const panel = tab === "members" ? <MemberChart stats={stats} /> : tab === "layout" ? <LayoutChart stats={stats} /> : <MessageChart stats={stats} />;

  return <motion.section
    className="dash-panel server-stats-card"
    aria-label={t("stats.cardAria")}
    initial={reduceMotion ? false : { opacity: 0, y: 14 }}
    animate={{ opacity: 1, y: 0 }}
    transition={reduceMotion ? { duration: 0 } : { duration: 0.42, ease: "easeOut" }}
  >
    <div className="panel-heading server-stats-heading">
      <div><span className="panel-kicker">{t("stats.kicker")}</span><h3>{t("stats.title")}</h3><p>{t("stats.subtitle", { window: reportingWindow(stats.activity, t) })}</p></div>
      <span className="panel-icon"><Activity /></span>
    </div>
    <div className="server-stat-metrics">
      <LiveMetric index={0} icon={<Users />} label={t("stats.membersNow")} value={stats.member_count} note={t("stats.membersNowNote")} />
      <LiveMetric index={1} icon={<BarChart3 />} label={t("stats.messages")} value={totals.messages} note={t("stats.acrossPeriod")} trend={trend.messages} />
      <LiveMetric index={2} icon={<Hash />} label={t("stats.joined")} value={totals.joins} note={t("stats.acrossPeriod")} trend={trend.joins} />
      <LiveMetric index={3} icon={<Users />} label={t("stats.netMembersLabel")} value={net} note={t("stats.joinedMinusLeft")} signed trend={trend.net} />
    </div>
    <div className={chartFresh ? "server-live-panel is-fresh" : "server-live-panel"}>
      <Tabs items={tabItems} value={tab} onValueChange={setTab} label={t("stats.cardAria")} renderPanel={() => panel} />
    </div>
    <div className="server-stats-footnote">{t("stats.footnote")}</div>
  </motion.section>;
}
