import type { TooltipProps } from "recharts";

type Fmt = (v: number | null) => string;

/** Shared hover card. Values wear text tokens; the colored dot carries identity. */
/** The x value in the card's header. Defaults to req/s, the recorded-runs axis;
 *  the live charts plot against elapsed seconds and pass their own. */
const reqPerS = (v: number) => `${v.toFixed(2)} req/s`;

export function ChartTooltip({ active, payload, label, unit, xFmt = reqPerS }:
  TooltipProps<number, string> & { unit: Fmt; xFmt?: (v: number) => string }) {
  if (!active || !payload?.length) return null;
  return (
    <div className="tooltip">
      <div className="t-head">{typeof label === "number" ? xFmt(label) : label}</div>
      {payload.map((p) => (
        <div className="t-row" key={String(p.dataKey)}>
          <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
            <span className="swatch" style={{ background: p.color, borderRadius: 2 }} />
            {p.name}
          </span>
          <b>{unit((p.value as number) ?? null)}</b>
        </div>
      ))}
    </div>
  );
}
