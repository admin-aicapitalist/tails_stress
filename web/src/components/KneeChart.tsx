import {
  CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import type { MetricName, Summary } from "../types";
import { PCTS, PCT_VAR, kneeRows, sloThreshold } from "../lib/select";
import { ms } from "../lib/format";
import { ChartTooltip } from "./Tooltip";
import { Legend } from "./Legend";

/** Latency against offered load — where the tail detaches from the median.
 *
 * Percentile depth is a magnitude, so it gets one hue stepped light->dark
 * rather than four unrelated categorical colours.
 */
export function KneeChart({ summary, metric, logY }: { summary: Summary; metric: MetricName; logY: boolean }) {
  const rows = kneeRows(summary, metric);
  const threshold = sloThreshold(summary, metric);
  const knee = summary.derived.knee;
  const capacity = summary.derived.max_rate_meeting_slo;

  if (rows.length === 0) return <div className="empty">No levels with an achieved rate.</div>;

  // Levels sit at uneven, often sub-1 rates, and Recharts' automatic ticks
  // collapse to a single label there. The measured rates are the meaningful
  // positions anyway, so use them directly.
  const ticks = rows.map((r) => r.rate);

  return (
    <>
      <Legend items={PCTS.map((p) => ({ label: p, color: PCT_VAR[p], dashed: p === "p999" }))} />
      <ResponsiveContainer width="100%" height={300}>
        <LineChart data={rows} margin={{ top: 14, right: 74, bottom: 26, left: 8 }}>
          <CartesianGrid stroke="var(--grid)" strokeDasharray="2 4" vertical={false} />
          <XAxis
            dataKey="rate" type="number" domain={["dataMin", "dataMax"]} ticks={ticks}
            tick={{ fill: "var(--text-secondary)", fontSize: 11 }}
            stroke="var(--border)" tickFormatter={(v: number) => v.toFixed(2)}
            label={{ value: "achieved request rate (req/s)", position: "insideBottom",
                     offset: -12, fill: "var(--text-secondary)", fontSize: 11 }}
          />
          <YAxis
            scale={logY ? "log" : "linear"} domain={logY ? ["auto", "auto"] : [0, "auto"]}
            allowDataOverflow={false}
            tick={{ fill: "var(--text-secondary)", fontSize: 11 }}
            stroke="var(--border)" width={64} tickCount={6}
            tickFormatter={(v: number) => (v >= 1000 ? `${(v / 1000).toFixed(1)}s` : `${Math.round(v)}ms`)}
          />
          <Tooltip content={<ChartTooltip unit={(v) => ms(v, 1)} />} cursor={{ stroke: "var(--text-muted)", strokeWidth: 1 }} />
          {threshold != null && (
            <ReferenceLine y={threshold} stroke="var(--status-critical)" strokeDasharray="5 4"
              label={{ value: `SLO ${ms(threshold)}`, position: "insideTopRight",
                       fill: "var(--status-critical)", fontSize: 10 }} />
          )}
          {capacity.value != null && (
            <ReferenceLine x={capacity.value} stroke="var(--status-good)" strokeDasharray="3 3"
              label={{ value: "SLO capacity", position: "top", fill: "var(--status-good)", fontSize: 10 }} />
          )}
          {knee.value != null && (
            <ReferenceLine x={knee.value} stroke="var(--text-muted)" strokeDasharray="3 3"
              label={{ value: "knee", position: "top", fill: "var(--text-muted)", fontSize: 10 }} />
          )}
          {PCTS.map((p) => (
            <Line key={p} type="monotone" dataKey={p} name={p} stroke={PCT_VAR[p]}
              strokeWidth={2} strokeDasharray={p === "p999" ? "5 4" : undefined}
              dot={{ r: 3, strokeWidth: 0, fill: PCT_VAR[p] }} activeDot={{ r: 5 }}
              connectNulls isAnimationActive={false} />
          ))}
        </LineChart>
      </ResponsiveContainer>
      <p className="sub" style={{ marginTop: 6 }}>{knee.method}</p>
    </>
  );
}
