import { useMemo } from "react";
import { ArrowDown, ArrowUp } from "lucide-react";
import {
  Area,
  AreaChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { useStrings } from "../../i18n";
import type { StaffAnalyticsDay } from "../../types";
import { Select } from "./Select";

type Translate = ReturnType<typeof useStrings>["t"];

const SERIES = [
  { key: "slash", labelKey: "analytics.kindSlash", color: "var(--mix-slash)", dash: undefined },
  { key: "prefix", labelKey: "analytics.kindPrefix", color: "var(--mix-prefix)", dash: "5 3" },
  { key: "context", labelKey: "analytics.kindContext", color: "var(--mix-context)", dash: "2 3" },
] as const;

type TrafficPoint = {
  date: string;
  label: string;
  fullLabel: string;
  slash: number;
  prefix: number;
  context: number;
  total: number;
};

type TooltipEntry = {
  dataKey?: string | number;
  value?: number | string;
  payload?: TrafficPoint;
};

type TrafficTooltipProps = {
  active?: boolean;
  payload?: readonly TooltipEntry[];
  label?: string | number;
  t: Translate;
};

function fullNumber(value: number) {
  return value.toLocaleString("en-US");
}

function axisTick(value: number) {
  if (value < 1000) return String(value);
  return `${(value / 1000).toFixed(value >= 10000 ? 0 : 1)}k`;
}

function dateLabel(date: string, rangeDays: number) {
  const options: Intl.DateTimeFormatOptions = rangeDays <= 7
    ? { weekday: "short" }
    : { month: "short", day: "numeric" };
  return new Intl.DateTimeFormat(undefined, options).format(new Date(`${date}T12:00:00`));
}

function fullDateLabel(date: string) {
  return new Intl.DateTimeFormat(undefined, {
    weekday: "short",
    month: "short",
    day: "numeric",
  }).format(new Date(`${date}T12:00:00`));
}

function TrafficTooltip({ active, payload, label, t }: TrafficTooltipProps) {
  if (!active || !payload?.length) return null;
  const point = payload[0]?.payload;
  return <div className="traffic-tooltip">
    <strong>{point?.fullLabel ?? label}</strong>
    {payload.map((entry) => {
      const series = SERIES.find((row) => row.key === entry.dataKey);
      if (!series) return null;
      return <div className="traffic-tooltip-row" key={series.key}>
        <span><i style={{ background: series.color }} />{t(series.labelKey)}</span>
        <b>{fullNumber(Number(entry.value ?? 0))}</b>
      </div>;
    })}
  </div>;
}

export function TrafficRangeSwitcher({ days, rangeDays, ranges, onRangeChange }: {
  days: StaffAnalyticsDay[];
  rangeDays: number;
  ranges: readonly number[];
  onRangeChange: (days: number) => void;
}) {
  const { t } = useStrings("dashboard");
  const points = useMemo<TrafficPoint[]>(() => days.map((day) => {
    const total = day.slash + day.prefix + day.context;
    return {
      date: day.date,
      label: dateLabel(day.date, rangeDays),
      fullLabel: fullDateLabel(day.date),
      slash: day.slash,
      prefix: day.prefix,
      context: day.context,
      total,
    };
  }), [days, rangeDays]);

  const total = points.reduce((sum, point) => sum + point.total, 0);
  const first = points[0]?.total ?? 0;
  const last = points[points.length - 1]?.total ?? 0;
  const rawDelta = first === 0 ? 0 : ((last - first) / first) * 100;
  const deltaPct = rawDelta === 0 ? 0 : rawDelta;
  const deltaUp = deltaPct >= 0;
  const deltaLabel = `${deltaUp ? "+" : ""}${deltaPct.toFixed(1)}%`;
  const changeTitle = t("analytics.trafficChange", { value: deltaLabel });
  const rangeOptions = ranges.map((value) => ({
    value: String(value),
    label: t("analytics.rangeDays", { days: value }),
  }));

  return <div className="traffic-chart">
    <div className="traffic-chart-head">
      <div className="traffic-chart-copy">
        <p className="traffic-chart-description">{t("analytics.trafficDescription", { days: rangeDays })}</p>
        <div className="traffic-chart-summary">
          <span className="traffic-chart-label">{t("analytics.trafficTotal")}</span>
          <strong>{fullNumber(total)}</strong>
          <span
            className={`traffic-chart-delta${deltaUp ? " is-up" : " is-down"}`}
            title={changeTitle}
            aria-label={changeTitle}
          >
            {deltaUp
              ? <ArrowUp data-icon="inline-start" size={12} aria-hidden="true" />
              : <ArrowDown data-icon="inline-start" size={12} aria-hidden="true" />}
            {deltaLabel}
          </span>
        </div>
      </div>
      <div className="traffic-chart-range">
        <Select
          options={rangeOptions}
          value={String(rangeDays)}
          onChange={(value) => onRangeChange(Number(value))}
          ariaLabel={t("analytics.chartWindow")}
          placeholder={null}
        />
      </div>
    </div>
    <div className="traffic-chart-plot" role="img" aria-label={t("analytics.chartAria")}>
      <ResponsiveContainer width="100%" height="100%">
        <AreaChart
          accessibilityLayer
          aria-label={t("analytics.chartAria")}
          data={points}
          margin={{ left: 0, right: 8, top: 8 }}
        >
          <defs>
            {SERIES.map((series) => <linearGradient
              id={`traffic-fill-${series.key}`}
              key={series.key}
              x1="0"
              y1="0"
              x2="0"
              y2="1"
            >
              <stop offset="5%" stopColor={series.color} stopOpacity={0.3} />
              <stop offset="95%" stopColor={series.color} stopOpacity={0.02} />
            </linearGradient>)}
          </defs>
          <CartesianGrid vertical={false} stroke="var(--line-soft)" />
          <XAxis
            dataKey="label"
            tickLine={false}
            axisLine={false}
            tickMargin={8}
            minTickGap={rangeDays > 14 ? 28 : 12}
            interval="preserveStartEnd"
            tick={{ fill: "var(--dim)", fontSize: 10 }}
          />
          <YAxis
            tickLine={false}
            axisLine={false}
            tickMargin={8}
            width={44}
            allowDecimals={false}
            tickFormatter={(value) => axisTick(Number(value))}
            tick={{ fill: "var(--dim)", fontSize: 10 }}
          />
          <Tooltip
            cursor={false}
            content={<TrafficTooltip t={t} />}
          />
          {SERIES.map((series) => <Area
            key={series.key}
            dataKey={series.key}
            name={t(series.labelKey)}
            type="monotone"
            stroke={series.color}
            strokeWidth={2}
            strokeDasharray={series.dash}
            fill={`url(#traffic-fill-${series.key})`}
            stackId={series.key}
            dot={false}
            activeDot={{ r: 3, strokeWidth: 0, fill: series.color }}
          />)}
        </AreaChart>
      </ResponsiveContainer>
    </div>
    <div className="traffic-chart-legend">
      {SERIES.map((series) => <span key={series.key}>
        <i style={{ background: series.color }} />{t(series.labelKey)}
      </span>)}
    </div>
  </div>;
}
