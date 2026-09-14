/** TypeScript mirror of tail_stress.summary/1.
 *
 * Kept hand-written and deliberately narrow: the dashboard reads the
 * normalized summary, never GuideLLM's own report, so a GuideLLM upgrade
 * cannot silently change what a published chart means.
 */

export const SCHEMA_VERSION = "tail_stress.summary/1";

export type Percentile = "p001" | "p01" | "p05" | "p10" | "p25" | "p50" | "p75" | "p90" | "p95" | "p99" | "p999";

export type Stat = {
  mean: number | null;
  median: number | null;
  std_dev: number | null;
  variance: number | null;
  min: number | null;
  max: number | null;
  count: number | null;
  total_sum: number | null;
} & Partial<Record<Percentile, number | null>>;

export type MetricName = "ttft_ms" | "itl_ms" | "tpot_ms" | "e2e_ms";

export interface Level {
  index: number;
  profile_kind: string;
  requested_rate: number | null;
  requested_concurrency: number | null;
  duration_s: number | null;
  counts: { successful: number; errored: number; incomplete: number; total: number };
  error_rate: number | null;
  achieved: {
    request_rate_mean: number | null;
    concurrency_mean: number | null;
    output_tokens_per_s_mean: number | null;
    total_tokens_per_s_mean: number | null;
  };
  tokens: {
    prompt_mean: number | null;
    output_mean: number | null;
    prompt_total: number | null;
    output_total: number | null;
    total_total: number | null;
  };
  metrics: Record<string, Stat>;
  slo: {
    attainment: number | null;
    goodput_rps: number | null;
    conforming: number;
    considered: number;
    excluded_incomplete: number;
    per_objective: Record<string, number | null>;
    definition: string;
  };
  notes: string[];
}

export interface Derived {
  attainment_target: number;
  max_rate_meeting_slo: { value: number | null; level_index: number | null; method: string };
  knee: { value: number | null; metric: string; baseline?: number; threshold?: number; factor?: number; method: string };
  max_goodput: { value: number | null; level_index: number | null };
  saturation: { value: boolean; throughput_regressed: boolean; error_rate_above_1pct: boolean };
  tail_amplification: { metric?: string; p99_over_p50: number | null; p999_over_p50: number | null };
}

export interface Summary {
  schema_version: string;
  run_id: string;
  scenario_name: string | null;
  label: string | null;
  created_utc: string | null;
  source: { tool: string; version: string | null; reports: string[] };
  target: {
    kind: string | null;
    base_url: string | null;
    model: string | null;
    request_format: string | null;
    stream: boolean | null;
  };
  workload: { data: Record<string, unknown> | null; tokenizer: Record<string, unknown> | null; seed: number | null };
  slo: Record<string, number> | null;
  provenance: Record<string, any>;
  levels: Level[];
  derived: Derived;
  notes: string[];
}

export interface IndexEntry {
  run_id: string;
  label: string | null;
  scenario_name: string | null;
  created_utc: string | null;
  model: string | null;
  base_url: string | null;
  n_levels: number;
  slo: Record<string, number> | null;
  max_rate_meeting_slo: number | null;
  knee: number | null;
  file: string;
}

export interface RunIndex {
  schema_version: string;
  runs: IndexEntry[];
}
