import type { Level, MetricName, Percentile, Summary } from "../types";

export const METRICS: { key: MetricName; label: string; caveat?: string }[] = [
  { key: "ttft_ms", label: "Time to first token" },
  { key: "e2e_ms", label: "End-to-end latency" },
  {
    key: "itl_ms",
    label: "Inter-token latency",
    caveat: "per-request average, not per-interval (guidellm#1145)",
  },
  {
    key: "tpot_ms",
    label: "Time per output token",
    caveat: "includes the first-token wait; differs from the common definition (guidellm#1144)",
  },
];

export const PCTS: Percentile[] = ["p50", "p95", "p99", "p999"];

export const PCT_VAR: Record<string, string> = {
  p50: "var(--pct-1)",
  p95: "var(--pct-2)",
  p99: "var(--pct-3)",
  p999: "var(--pct-4)",
};

export const SERIES_VARS = ["var(--series-1)", "var(--series-2)", "var(--series-3)"];

export const rate = (level: Level): number | null => level.achieved.request_rate_mean;

export function stat(level: Level, metric: MetricName, pct: Percentile): number | null {
  return level.metrics?.[metric]?.[pct] ?? null;
}

/** One row per level: achieved rate on x, every percentile as a series. */
export function kneeRows(summary: Summary, metric: MetricName) {
  return summary.levels
    .filter((l) => rate(l) != null)
    .map((l) => ({
      rate: rate(l) as number,
      concurrency: l.requested_concurrency,
      errorRate: l.error_rate ?? 0,
      ...Object.fromEntries(PCTS.map((p) => [p, stat(l, metric, p)])),
    }))
    .sort((a, b) => a.rate - b.rate);
}

export function sloRows(summary: Summary) {
  return summary.levels
    .filter((l) => rate(l) != null)
    .map((l) => ({
      rate: rate(l) as number,
      attainment: l.slo.attainment == null ? null : l.slo.attainment * 100,
      goodput: l.slo.goodput_rps,
      errorRate: (l.error_rate ?? 0) * 100,
      concurrency: l.requested_concurrency,
    }))
    .sort((a, b) => a.rate - b.rate);
}

/** Overlay rows keyed by run id, aligned on achieved rate. */
export function overlayRows(summaries: Summary[], metric: MetricName, pct: Percentile) {
  const points: { rate: number; [runId: string]: number | null }[] = [];
  for (const s of summaries) {
    for (const l of s.levels) {
      const r = rate(l);
      if (r == null) continue;
      points.push({ rate: r, [s.run_id]: stat(l, metric, pct) } as any);
    }
  }
  return points.sort((a, b) => a.rate - b.rate);
}

export const sloThreshold = (summary: Summary, metric: MetricName): number | null => {
  const slo = summary.slo ?? {};
  const key = metric === "e2e_ms" ? "e2el_ms" : metric;
  const v = slo[key];
  return typeof v === "number" ? v : null;
};
