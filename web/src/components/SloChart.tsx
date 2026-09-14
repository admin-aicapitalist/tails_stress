import {
  Bar, CartesianGrid, ComposedChart, Line, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import type { Summary } from "../types";
import { sloRows } from "../lib/select";
import { num, pct } from "../lib/format";
import { ChartTooltip } from "./Tooltip";
import { Legend } from "./Legend";

/** Attainment and the error rate share a percentage axis on purpose.
 *
 * They are the same unit and they answer one question together: an attainment
 * drop caused by rejections is a different failure from one caused by latency,
 * and putting them on one scale makes which-is-which unmissable. Goodput is a
 * rate, so it gets its own chart rather than a second y-axis.
 */
export function SloChart({ summary }: { summary: Summary }) {
  const rows = sloRows(summary);
  const target = summary.derived.attainment_target * 100;
  if (rows.length === 0) return <div className="empty">No levels with an achieved rate.</div>;
  const ticks = rows.map((r) => r.rate);

  return (
    <>
      <Legend
        items={[
          { label: "SLO attainment", color: "var(--series-1)" },
          { label: "error rate", color: "var(--status-critical)" },
        ]}
      />
      <ResponsiveContainer width="100%" height={230}>
        <ComposedChart data={rows} margin={{ top: 14, right: 74, bottom: 26, left: 8 }}>
          <CartesianGrid stroke="var(--grid)" strokeDasharray="2 4" vertical={false} />
          <XAxis dataKey="rate" type="number" domain={["dataMin", "dataMax"]} ticks={ticks}
            tick={{ fill: "var(--text-secondary)", fontSize: 11 }} stroke="var(--border)"
            tickFormatter={(v: number) => v.toFixed(2)}
            label={{ value: "achieved request rate (req/s)", position: "insideBottom",
                     offset: -12, fill: "var(--text-secondary)", fontSize: 11 }} />
          <YAxis domain={[0, 100]} width={46} stroke="var(--border)"
            tick={{ fill: "var(--text-secondary)", fontSize: 11 }}
            tickFormatter={(v: number) => `${v}%`} />
          <Tooltip content={<ChartTooltip unit={(v) => (v == null ? "—" : `${v.toFixed(1)}%`)} />}
            cursor={{ stroke: "var(--text-muted)", strokeWidth: 1 }} />
          <ReferenceLine y={target} stroke="var(--status-good)" strokeDasharray="5 4"
            label={{ value: `target ${target}%`, position: "insideTopRight",
                     fill: "var(--status-good)", fontSize: 10 }} />
          <Line type="monotone" dataKey="attainment" name="SLO attainment" stroke="var(--series-1)"
            strokeWidth={2} dot={{ r: 3, strokeWidth: 0, fill: "var(--series-1)" }} connectNulls isAnimationActive={false} />
          <Line type="monotone" dataKey="errorRate" name="error rate" stroke="var(--status-critical)"
            strokeWidth={2} strokeDasharray="4 3" dot={{ r: 3, strokeWidth: 0, fill: "var(--status-critical)" }}
            connectNulls isAnimationActive={false} />
        </ComposedChart>
      </ResponsiveContainer>

      <h3 style={{ marginTop: 14 }}>Goodput — conforming requests per second</h3>
      <ResponsiveContainer width="100%" height={170}>
        <ComposedChart data={rows} margin={{ top: 14, right: 74, bottom: 26, left: 8 }}>
          <CartesianGrid stroke="var(--grid)" strokeDasharray="2 4" vertical={false} />
          <XAxis dataKey="rate" type="number" domain={["dataMin", "dataMax"]} ticks={ticks}
            tick={{ fill: "var(--text-secondary)", fontSize: 11 }} stroke="var(--border)"
            tickFormatter={(v: number) => v.toFixed(2)}
            label={{ value: "achieved request rate (req/s)", position: "insideBottom",
                     offset: -12, fill: "var(--text-secondary)", fontSize: 11 }} />
          <YAxis width={46} stroke="var(--border)" tickCount={5}
            tick={{ fill: "var(--text-secondary)", fontSize: 11 }} />
          <Tooltip content={<ChartTooltip unit={(v) => (v == null ? "—" : `${v.toFixed(2)} req/s`)} />}
            cursor={{ fill: "var(--surface-2)" }} />
          <Bar dataKey="goodput" name="goodput" fill="var(--series-3)" radius={[4, 4, 0, 0]} isAnimationActive={false} />
        </ComposedChart>
      </ResponsiveContainer>
      <p className="sub">{summary.levels[0]?.slo.definition}</p>
      <p className="sub">
        Peak goodput {num(summary.derived.max_goodput.value)} req/s ·
        {" "}attainment target {pct(summary.derived.attainment_target, 0)}
      </p>
    </>
  );
}
