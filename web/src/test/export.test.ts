import { describe, expect, it } from "vitest";
import { levelRows, toCsv, toMarkdown, toReport, liveExport, LIVE_SCHEMA } from "../lib/export";
import type { Level, Summary } from "../types";

const level = (over: Partial<Level> = {}): Level => ({
  index: 0, profile_kind: "concurrent", requested_rate: null, requested_concurrency: 4,
  duration_s: 30,
  counts: { successful: 30, errored: 10, incomplete: 1, total: 41 },
  error_rate: 0.25,
  achieved: { request_rate_mean: 1.4, concurrency_mean: 3.8, output_tokens_per_s_mean: 90, total_tokens_per_s_mean: 400 },
  tokens: { prompt_mean: 256, output_mean: 64, prompt_total: 7680, output_total: 1920, total_total: 9600 },
  metrics: { ttft_ms: { mean: 800, median: 780, std_dev: 200, variance: 40000, min: 500, max: 3000, count: 30, total_sum: 24000, p50: 780, p95: 1800, p99: 2600, p999: 2900 } },
  slo: { attainment: 0.73, goodput_rps: 1.0, conforming: 22, considered: 30, excluded_incomplete: 1, per_objective: {}, definition: "..." },
  notes: [],
  ...over,
});

const summary = (): Summary => ({
  schema_version: "tail_stress.summary/1", run_id: "r1", scenario_name: "gemma4-maas",
  label: "Gemma 4", created_utc: "2026-09-16T09:00:00Z",
  source: { tool: "guidellm", version: "0.7.3", reports: [] },
  target: { kind: "openai_http", base_url: "https://x/openapi", model: "google/gemma", request_format: "/chat/completions", stream: true },
  workload: { data: { prompt_tokens: 256, output_tokens: 64 }, tokenizer: null, seed: 42 },
  slo: { ttft_ms: 1000 },
  provenance: { guidellm: { version: "0.7.3" } },
  levels: [level(), level({ index: 1, requested_concurrency: 8 })],
  derived: {
    attainment_target: 0.99,
    max_rate_meeting_slo: { value: null, level_index: null, method: "none qualified" },
    knee: { value: null, metric: "ttft_ms.p99", method: "no knee in range" },
    max_goodput: { value: 1.0, level_index: 0 },
    saturation: { value: true, throughput_regressed: false, error_rate_above_1pct: true },
    tail_amplification: { p99_over_p50: 3.3, p999_over_p50: 3.7 },
  },
  notes: ["itl_ms is a per-request average (guidellm#1145)."],
});

describe("csv", () => {
  it("emits one header row and one row per level", () => {
    const lines = toCsv(levelRows(summary().levels, "ttft_ms")).split("\n");
    expect(lines).toHaveLength(3);
    expect(lines[0].split(",")).toContain("ttft_ms_p99_ms");
  });

  it("quotes values containing a delimiter, per RFC 4180", () => {
    expect(toCsv([["a,b", 'say "hi"', "plain"]]))
      .toBe('"a,b","say ""hi""",plain');
  });

  it("renders a null metric as empty rather than the string null", () => {
    const l = level({ metrics: {} });
    expect(toCsv(levelRows([l], "ttft_ms"))).not.toContain("null");
  });
});

describe("markdown", () => {
  it("is valid GFM: outer pipes and a separator row", () => {
    // The previous export joined cells with " | " and produced neither, so it
    // pasted into a document as a run-on line instead of a table.
    const lines = toMarkdown([["a", "b"], [1, 2]]).split("\n");
    expect(lines[0]).toBe("| a | b |");
    expect(lines[1]).toBe("| --- | --- |");
    expect(lines[2]).toBe("| 1 | 2 |");
  });

  it("escapes pipes inside cells so they cannot break the table", () => {
    expect(toMarkdown([["a|b"]])).toContain("a\\|b");
  });

  it("separator width matches the header", () => {
    const [head, sep] = toMarkdown(levelRows(summary().levels, "ttft_ms")).split("\n");
    expect(sep.split("|").length).toBe(head.split("|").length);
  });
});

describe("report", () => {
  it("carries method, results, derived and caveats", () => {
    const md = toReport(summary(), "ttft_ms");
    for (const section of ["## Method", "## Results", "## Derived", "## Caveats"]) {
      expect(md).toContain(section);
    }
  });

  it("states the run id and model so a pasted table is traceable", () => {
    const md = toReport(summary(), "ttft_ms");
    expect(md).toContain("r1");
    expect(md).toContain("google/gemma");
  });

  it("includes the caveats verbatim — a p99 without its definition is the failure mode", () => {
    expect(toReport(summary(), "ttft_ms")).toContain("guidellm#1145");
  });

  it("reports a null derived value without printing null", () => {
    expect(toReport(summary(), "ttft_ms")).toContain("no knee in range");
  });
});

describe("live export", () => {
  it("labels itself with the live schema and why it is not comparable", () => {
    const out = JSON.parse(liveExport({ elapsed_s: 5 } as any, { model: "m" }));
    expect(out.schema_version).toBe(LIVE_SCHEMA);
    expect(out.schema_version).not.toBe("tail_stress.summary/1");
    expect(out.note).toMatch(/not directly comparable/i);
  });
});
