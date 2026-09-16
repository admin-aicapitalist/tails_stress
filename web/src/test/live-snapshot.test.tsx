import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import App from "../App";

const OUT = process.env.TAIL_STRESS_LIVE_SNAPSHOT;

const CONFIG = {
  version: "0.1.0", project_configured: true,
  default_base_url: "https://aiplatform.googleapis.com/v1beta1/projects/PROJECT/locations/global/endpoints/openapi",
  regions: ["global", "us-central1"],
  models: [{ id: "google/gemma-4-26b-a4b-it-maas", provider: "vertex", regions: ["global"], note: "MaaS · shared pool, expect 429s" }],
  providers: ["vertex", "cloudflare", "openai_compatible"],
  request_formats: ["/chat/completions"],
  limits: { max_concurrency: 64, max_duration_s: 300, max_output_tokens: 4096 },
  auth: { ok: true, principal: "sa@example.iam.gserviceaccount.com" },
};

const at = (t: number, err: number, rps: number, p50: number, p95: number, p99: number) => ({
  type: "tick", at: t,
  stats: {
    elapsed_s: t, total: Math.round(rps * t), ok: Math.round(rps * t * (1 - err)),
    errored: Math.round(rps * t * err), error_rate: err, rps, goodput_rps: rps * (1 - err),
    output_tokens_per_s: rps * (1 - err) * 64, total_tokens_per_s: rps * (1 - err) * 320,
    output_tokens_total: Math.round(rps * t * 64), reasoning_tokens_total: 0,
    prompt_tokens_total: Math.round(rps * t * 256), errors_by_status: { "429": Math.round(rps * t * err) },
    ttft_ms: { n: 10, p50, p90: p95 * 0.9, p95, p99, max: p99 * 1.1 },
    e2e_ms: { n: 10, p50: p50 * 1.8, p90: 0, p95: 0, p99: 0, max: 0 },
    itl_ms: { n: 10, p50: 15, p90: 18, p95: 20, p99: 25, max: 30 },
  },
});

function sse(events: unknown[]) {
  const bytes = new TextEncoder().encode(events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join(""));
  return { ok: true, status: 200, body: { getReader() {
    let sent = false;
    return { read: async () => sent ? { done: true } : ((sent = true), { done: false, value: bytes }) };
  } } };
}

it.runIf(OUT)("snapshots the live console mid-run", async () => {
  global.fetch = vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    if (u.includes("api/config")) return { ok: true, status: 200, json: async () => CONFIG };
    if (u.endsWith("/events")) return sse([
      { type: "started", params: {}, at: 0 },
      at(2, 0.05, 1.2, 520, 900, 1200), at(5, 0.18, 3.4, 610, 1400, 2600),
      at(9, 0.31, 5.1, 680, 1900, 4100), at(13, 0.46, 6.2, 720, 2400, 5600),
      at(17, 0.52, 6.0, 810, 2900, 6900),
    ]);
    if (u.includes("api/runs") && init?.method === "POST") return { ok: true, status: 200, json: async () => ({ run_id: "x" }) };
    return { ok: false, status: 404, json: async () => ({}) };
  }) as unknown as typeof fetch;

  const { container } = render(<App />);
  await userEvent.click(await screen.findByRole("button", { name: /Go/ }));
  await waitFor(() => expect(screen.getByRole("heading", { name: "Throughput" })).toBeInTheDocument());
  await userEvent.click(screen.getByRole("button", { name: /how much traffic/i }));
  await new Promise((r) => setTimeout(r, 400));

  const css = readFileSync(join(__dirname, "../theme.css"), "utf8");
  writeFileSync(OUT!, `<!doctype html><html><head><meta charset="utf-8"><style>${css}</style></head><body>${container.innerHTML}</body></html>`);
});
