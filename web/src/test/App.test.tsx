import { readFileSync } from "node:fs";
import { join } from "node:path";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";

// Committed copies, so the suite does not depend on a local `tail-stress ingest`.
const RUNS = join(__dirname, "fixtures");

const CONFIG = {
  version: "0.1.0",
  project_configured: true,
  default_base_url: "https://example.invalid/openapi",
  regions: ["global", "us-central1"],
  models: [
    { id: "google/gemma-4-26b-a4b-it-maas", provider: "vertex", regions: ["global"], note: "MaaS · shared pool" },
    { id: "google/gemini-3.8-flash", provider: "vertex", regions: ["global"], note: "first-party \u00b7 newest workhorse" },
    { id: "some/regional-only-model", provider: "vertex", regions: ["us-central1"], note: "regional only" },
  ],
  providers: ["vertex", "cloudflare", "openai_compatible"],
  request_formats: ["/chat/completions", "/v1/chat/completions"],
  limits: { max_concurrency: 64, max_duration_s: 300, max_output_tokens: 4096 },
  auth: { ok: true, principal: "sa@example.iam.gserviceaccount.com" },
};

/** Serve the real ingested files and a stub server config. */
function mockFetch(overrides: Record<string, unknown> = {}) {
  return vi.fn(async (url: string) => {
    const u = String(url);
    if (u.includes("api/config")) {
      return { ok: true, status: 200, json: async () => ({ ...CONFIG, ...overrides }) };
    }
    const name = u.split("/runs/")[1];
    try {
      return { ok: true, status: 200, json: async () => JSON.parse(readFileSync(join(RUNS, name), "utf8")) };
    } catch {
      return { ok: false, status: 404, json: async () => ({}) };
    }
  }) as unknown as typeof fetch;
}

const openRuns = async () => {
  await userEvent.click(await screen.findByRole("button", { name: /Recorded runs/ }));
};

describe("live console", () => {
  beforeEach(() => { global.fetch = mockFetch(); });

  it("is the default tab and exposes the load parameters", async () => {
    render(<App />);
    // "Live console" names both the tab and the panel heading.
    expect(await screen.findByRole("heading", { name: "Live console" })).toBeInTheDocument();
    for (const field of ["model", "region", "concurrency", "duration (s)", "prompt tokens", "output tokens"]) {
      expect(screen.getByLabelText(field)).toBeInTheDocument();
    }
    expect(screen.getByRole("button", { name: /Go/ })).toBeInTheDocument();
  });

  it("clamps a parameter to the server-enforced limit", async () => {
    render(<App />);
    const field = await screen.findByLabelText("concurrency");
    await userEvent.clear(field);
    await userEvent.type(field, "9999");
    // The browser must not be able to ask for more load than the server allows.
    expect(Number((field as HTMLInputElement).value)).toBeLessThanOrEqual(CONFIG.limits.max_concurrency);
  });

  it("switches region when a model is only served elsewhere", async () => {
    // Getting this pairing wrong yields either FAILED_PRECONDITION or a 404
    // that reads like a bad model id, so the UI follows the model's home.
    render(<App />);
    const model = await screen.findByLabelText("model");
    const region = () => (screen.getByLabelText("region") as HTMLSelectElement).value;

    await userEvent.selectOptions(model, "some/regional-only-model");
    expect(region()).toBe("us-central1");

    // ...and back, since Gemini 3 and the MaaS models are global-only.
    await userEvent.selectOptions(model, "google/gemini-3.8-flash");
    expect(region()).toBe("global");
  });

  it("reveals endpoint overrides behind the advanced toggle", async () => {
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: "advanced" }));
    expect(screen.getByLabelText("endpoint override")).toBeInTheDocument();
    expect(screen.getByLabelText("temperature")).toBeInTheDocument();
    expect(screen.getByLabelText("request path")).toBeInTheDocument();
  });

  it("warns when the server has no project configured", async () => {
    global.fetch = mockFetch({ project_configured: false });
    render(<App />);
    expect(await screen.findByText(/No project configured/)).toBeInTheDocument();
  });
});

describe("recorded runs", () => {
  beforeEach(() => { global.fetch = mockFetch(); });

  it("lists the ingested runs", async () => {
    render(<App />);
    await openRuns();
    await waitFor(() => expect(screen.getAllByText(/Gemma-4-26B-A4B-IT/).length).toBeGreaterThan(0));
    expect(screen.getAllByText(/Mock server/).length).toBeGreaterThan(0);
  });

  it("renders the KPI row from derived values", async () => {
    render(<App />);
    await openRuns();
    await waitFor(() => expect(screen.getByText("max rate meeting SLO")).toBeInTheDocument());
    expect(screen.getByText("tail p99 / p50")).toBeInTheDocument();
  });

  it("shows the per-level table with real values", async () => {
    render(<App />);
    await openRuns();
    await waitFor(() => expect(screen.getByText(/Per-level detail/)).toBeInTheDocument());
    expect(screen.getAllByText("conc 1").length).toBeGreaterThan(0);
  });

  it("surfaces the caveats next to the numbers", async () => {
    render(<App />);
    await openRuns();
    await waitFor(() => expect(screen.getByText(/Read these before quoting/)).toBeInTheDocument());
    expect(screen.getByText(/guidellm#1145/)).toBeInTheDocument();
  });

  it("reports a schema mismatch instead of rendering wrong numbers", async () => {
    global.fetch = vi.fn(async (url: string) =>
      String(url).includes("api/config")
        ? { ok: true, status: 200, json: async () => CONFIG }
        : { ok: true, status: 200, json: async () => ({ schema_version: "tail_stress.summary/99", runs: [] }) },
    ) as unknown as typeof fetch;
    render(<App />);
    await openRuns();
    await waitFor(() => expect(screen.getByText(/Could not load recorded runs/)).toBeInTheDocument());
  });

  it("explains an empty index rather than rendering blank", async () => {
    global.fetch = vi.fn(async (url: string) =>
      String(url).includes("api/config")
        ? { ok: true, status: 200, json: async () => CONFIG }
        : { ok: true, status: 200, json: async () => ({ schema_version: "tail_stress.summary/1", runs: [] }) },
    ) as unknown as typeof fetch;
    render(<App />);
    await openRuns();
    await waitFor(() => expect(screen.getByText(/No runs ingested yet/)).toBeInTheDocument());
  });
});
