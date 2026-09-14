import {
  CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import type { MetricName, Percentile, Summary } from "../types";
import { SERIES_VARS, overlayRows } from "../lib/select";
import { ms } from "../lib/format";
import { ChartTooltip } from "./Tooltip";
import { Legend } from "./Legend";

/** The thing GuideLLM's own report cannot do: several runs on shared axes. */
export function OverlayChart({
  summaries, metric, pct, logY,
}: { summaries: Summary[]; metric: MetricName; pct: Percentile; logY: boolean }) {
  const rows = overlayRows(summaries, metric, pct);
  if (summaries.length === 0) return <div className="empty">Select at least one run.</div>;

  const colorOf = (i: number) => SERIES_VARS[i % SERIES_VARS.length];
  const ticks = Array.from(new Set(rows.map((r) => r.rate))).sort((a, b) => a - b);
  return (
    <>
      <Legend items={summaries.map((s, i) => ({ label: s.label ?? s.run_id, color: colorOf(i) }))} />
      <ResponsiveContainer width="100%" height={300}>
        <LineChart data={rows} margin={{ top: 14, right: 24, bottom: 26, left: 8 }}>
          <CartesianGrid stroke="var(--grid)" strokeDasharray="2 4" vertical={false} />
          <XAxis dataKey="rate" type="number" domain={["dataMin", "dataMax"]} ticks={ticks}
            tick={{ fill: "var(--text-secondary)", fontSize: 11 }} stroke="var(--border)"
            tickFormatter={(v: number) => v.toFixed(2)}
            label={{ value: "achieved request rate (req/s)", position: "insideBottom",
                     offset: -12, fill: "var(--text-secondary)", fontSize: 11 }} />
          <YAxis scale={logY ? "log" : "linear"} domain={logY ? ["auto", "auto"] : [0, "auto"]}
            width={64} tickCount={6} stroke="var(--border)" tick={{ fill: "var(--text-secondary)", fontSize: 11 }}
            tickFormatter={(v: number) => (v >= 1000 ? `${(v / 1000).toFixed(1)}s` : `${Math.round(v)}ms`)} />
          <Tooltip content={<ChartTooltip unit={(v) => ms(v, 1)} />} cursor={{ stroke: "var(--text-muted)", strokeWidth: 1 }} />
          {summaries.map((s, i) => (
            <Line key={s.run_id} type="monotone" dataKey={s.run_id} name={s.label ?? s.run_id}
              stroke={colorOf(i)} strokeWidth={2} dot={{ r: 3, strokeWidth: 0, fill: colorOf(i) }}
              activeDot={{ r: 5 }} connectNulls isAnimationActive={false} />
          ))}
        </LineChart>
      </ResponsiveContainer>
      <p className="sub" style={{ marginTop: 6 }}>{metric} {pct} by achieved request rate</p>
    </>
  );
}
