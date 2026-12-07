import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { ChartTooltip } from "../components/Tooltip";

const CONFIG = {
  version: "0.1.0", project_configured: true,
  default_base_url: "https://aiplatform.googleapis.com/v1beta1/projects/P/locations/global/endpoints/openapi",
  regions: ["global", "us-central1"],
  models: [{ id: "google/gemma-4-26b-a4b-it-maas", provider: "vertex", regions: ["global"], note: "MaaS" }],
  providers: ["vertex", "cloudflare", "openai_compatible"],
  request_formats: ["/chat/completions"],
  limits: { max_concurrency: 64, max_duration_s: 300, max_output_tokens: 4096 },
  auth: { ok: true, principal: "sa@example.iam.gserviceaccount.com" },
};

const stats = (over: Record<string, unknown> = {}) => ({
  elapsed_s: 5, total: 40, ok: 30, errored: 10, error_rate: 0.25,
  rps: 6.4, goodput_rps: 4.8, output_tokens_per_s: 410, total_tokens_per_s: 2050, output_tokens_total: 1920, reasoning_tokens_total: 0,
  prompt_tokens_total: 10240, errors_by_status: { "429": 10 },
  ttft_ms: { n: 300, undersampled: [], p50: 800, p90: 1500, p95: 1800, p99: 2200, max: 2500 },
  e2e_ms: { n: 30, p50: 1400, p90: 2000, p95: 2200, p99: 2600, max: 3000 },
  itl_ms: { n: 30, p50: 15, p90: 18, p95: 20, p99: 25, max: 30 },
  ...over,
});

/** An SSE body the client's reader can consume, so the whole live path runs. */
function sseStream(events: unknown[]) {
  const text = events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join("");
  const bytes = new TextEncoder().encode(text);
  return {
    ok: true, status: 200,
    body: {
      getReader() {
        let sent = false;
        return {
          read: async () =>
            sent ? { done: true, value: undefined } : ((sent = true), { done: false, value: bytes }),
        };
      },
    },
  };
}

describe("live run", () => {
  beforeEach(() => {
    global.fetch = vi.fn(async (url: string, init?: RequestInit) => {
      const u = String(url);
      if (u.includes("api/config")) return { ok: true, status: 200, json: async () => CONFIG };
      if (u.includes("api/runs/") && u.endsWith("/events")) {
        return sseStream([
          { type: "started", params: {}, at: 0 },
          { type: "tick", at: 1, stats: stats({ elapsed_s: 2, rps: 3.1 }) },
          { type: "tick", at: 2, stats: stats() },
          { type: "finished", at: 3, stats: stats({ elapsed_s: 8 }) },
        ]);
      }
      if (u.includes("api/runs") && init?.method === "POST") {
        return { ok: true, status: 200, json: async () => ({ run_id: "abc123" }) };
      }
      return { ok: false, status: 404, json: async () => ({}) };
    }) as unknown as typeof fetch;
  });

  it("streams a run and fills the KPI row", async () => {
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: /Go/ }));
    await waitFor(() => expect(screen.getByText("25.0%")).toBeInTheDocument()); // error rate
    expect(screen.getByText("40")).toBeInTheDocument();       // requests
    expect(screen.getByText("800 ms")).toBeInTheDocument();   // TTFT p50
    expect(screen.getByText("2.20 s")).toBeInTheDocument();   // TTFT p99, formatted as seconds
  });

  it("charts error rate and throughput on separate scales", async () => {
    // Percent and req/s share no meaningful axis: 25% and 6.4 req/s on one
    // scale makes both unreadable, which is what this replaced.
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: /Go/ }));
    await waitFor(() => expect(screen.getByRole("heading", { name: "Error rate" })).toBeInTheDocument());
    expect(screen.getByRole("heading", { name: "Throughput" })).toBeInTheDocument();
    // The percentage axis is fixed 0-100 so a small error rate is not magnified.
    expect(screen.getByText("100%")).toBeInTheDocument();
    expect(screen.getByText("req/s")).toBeInTheDocument();
  });

  it("reports token throughput, not just request rate", async () => {
    // req/s rewards whichever model answers most briefly; tok/s is what
    // actually compares generation speed across models.
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: /Go/ }));
    await waitFor(() => expect(screen.getByText("output tok/s")).toBeInTheDocument());
    expect(screen.getByText("410")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Output tokens per second" })).toBeInTheDocument();
  });

  it("breaks errors out by status so 429s are visible as themselves", async () => {
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: /Go/ }));
    await waitFor(() => expect(screen.getByText("429×10")).toBeInTheDocument());
  });
});

describe("traffic scale guide", () => {
  beforeEach(() => {
    global.fetch = vi.fn(async (url: string, init?: RequestInit) => {
      const u = String(url);
      if (u.includes("api/config")) return { ok: true, status: 200, json: async () => CONFIG };
      if (u.endsWith("/events")) return sseStream([{ type: "finished", at: 1, stats: stats() }]);
      if (u.includes("api/runs") && init?.method === "POST") {
        return { ok: true, status: 200, json: async () => ({ run_id: "abc123" }) };
      }
      return { ok: false, status: 404, json: async () => ({}) };
    }) as unknown as typeof fetch;
  });

  it("explains the tiers on demand", async () => {
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: /how much traffic/i }));
    for (const tier of ["Home lab", "Coffee shop", "Mid-size SaaS", "Large SaaS", "Hyperscale"]) {
      expect(screen.getByText(tier)).toBeInTheDocument();
    }
  });

  it("derives req/s from measured latency, not a guess", async () => {
    // Concurrency and rate are not interchangeable for LLM calls: at 800ms p50,
    // 4 streams is ~5 req/s, and at 8s it would be 0.5.
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: /Go/ }));
    await waitFor(() => expect(screen.getByText("25.0%")).toBeInTheDocument());
    await userEvent.click(screen.getByRole("button", { name: /how much traffic/i }));
    // default concurrency 4, p50 800ms -> 4 / 0.8 = 5.0
    expect(screen.getByText("5.0 req/s")).toBeInTheDocument();
    // A tier spanning 8-16 streams implies a rate range, not one number.
    expect(screen.getByText("~10.0–20.0")).toBeInTheDocument();
  });

  it("says so when there is no measurement yet", async () => {
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: /how much traffic/i }));
    expect(screen.getByText(/recomputed from your own measured latency/)).toBeInTheDocument();
  });
});

describe("sample-size honesty", () => {
  beforeEach(() => {
    global.fetch = vi.fn(async (url: string, init?: RequestInit) => {
      const u = String(url);
      if (u.includes("api/config")) return { ok: true, status: 200, json: async () => CONFIG };
      if (u.endsWith("/events")) return sseStream([{ type: "finished", at: 1, stats: stats() }]);
      if (u.includes("api/runs") && init?.method === "POST") {
        return { ok: true, status: 200, json: async () => ({ run_id: "abc123" }) };
      }
      return { ok: false, status: 404, json: async () => ({}) };
    }) as unknown as typeof fetch;
  });

  it("warns when p99 comes from too few requests", async () => {
    // The cross-provider comparison hit exactly this: a p99 over 13 requests is
    // the slowest request, not a percentile.
    global.fetch = vi.fn(async (url: string, init?: RequestInit) => {
      const u = String(url);
      if (u.includes("api/config")) return { ok: true, status: 200, json: async () => CONFIG };
      if (u.includes("api/runs") && init?.method === "POST") {
        return { ok: true, status: 200, json: async () => ({ run_id: "r1" }) };
      }
      const s = stats({ ttft_ms: { n: 13, undersampled: ["p90", "p95", "p99"], p50: 800, p90: 1500, p95: 1800, p99: 20681, max: 20681 } });
      const bytes = new TextEncoder().encode(`data: ${JSON.stringify({ type: "finished", at: 1, stats: s })}\n\n`);
      return { ok: true, status: 200, body: { getReader() {
        let sent = false;
        return { read: async () => sent ? { done: true } : ((sent = true), { done: false, value: bytes }) };
      } } };
    }) as unknown as typeof fetch;

    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: /Go/ }));
    await waitFor(() => expect(screen.getByText(/Too few samples for a p99/)).toBeInTheDocument());
    expect(screen.getByText(/only 13 samples/)).toBeInTheDocument();
  });

  it("stays quiet when the sample is adequate", async () => {
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: /Go/ }));
    await waitFor(() => expect(screen.getByText("25.0%")).toBeInTheDocument());
    expect(screen.queryByText(/Too few samples/)).not.toBeInTheDocument();
  });
});

describe("live tooltip", () => {
  it("labels the x value as time, not as a request rate", () => {
    render(<ChartTooltip active label={13} payload={[{ dataKey: "v", name: "output tokens/s", value: 140, color: "#f00" }] as any}
      unit={(v) => `${v} tok/s`} xFmt={(s) => `${s.toFixed(0)} s elapsed`} />);
    expect(screen.getByText("13 s elapsed")).toBeInTheDocument();
    expect(screen.queryByText(/req\/s/)).not.toBeInTheDocument();
  });
});
