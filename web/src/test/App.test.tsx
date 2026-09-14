import { readFileSync } from "node:fs";
import { join } from "node:path";
import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";

// Committed copies, so the suite does not depend on a local `tail-stress ingest`.
const RUNS = join(__dirname, "fixtures");

/** Serve the real ingested files, so this exercises the same data the
 *  dashboard loads in the browser rather than a hand-written stub. */
function mockFetch() {
  return vi.fn(async (url: string) => {
    const name = String(url).split("/runs/")[1];
    try {
      return { ok: true, status: 200, json: async () => JSON.parse(readFileSync(join(RUNS, name), "utf8")) };
    } catch {
      return { ok: false, status: 404, json: async () => ({}) };
    }
  }) as unknown as typeof fetch;
}

describe("dashboard", () => {
  beforeEach(() => {
    global.fetch = mockFetch();
  });

  it("lists the ingested runs", async () => {
    render(<App />);
    // Both names also appear in the overlay legend, so match all occurrences.
    await waitFor(() => expect(screen.getAllByText(/Gemma-4-26B-A4B-IT/).length).toBeGreaterThan(0));
    expect(screen.getAllByText(/Mock server/).length).toBeGreaterThan(0);
  });

  it("renders the KPI row from derived values", async () => {
    render(<App />);
    await waitFor(() => expect(screen.getByText("max rate meeting SLO")).toBeInTheDocument());
    expect(screen.getByText("tail p99 / p50")).toBeInTheDocument();
    expect(screen.getByText("tokens billed")).toBeInTheDocument();
  });

  it("shows the per-level table with real percentile values", async () => {
    render(<App />);
    await waitFor(() => expect(screen.getByText(/Per-level detail/)).toBeInTheDocument());
    // The Gemma run's first level ran at concurrency 1.
    expect(screen.getAllByText("conc 1").length).toBeGreaterThan(0);
  });

  it("surfaces the caveats next to the numbers", async () => {
    render(<App />);
    await waitFor(() => expect(screen.getByText(/Read these before quoting/)).toBeInTheDocument());
    expect(screen.getByText(/guidellm#1145/)).toBeInTheDocument();
  });

  it("reports a schema mismatch instead of rendering wrong numbers", async () => {
    global.fetch = vi.fn(async () => ({
      ok: true, status: 200,
      json: async () => ({ schema_version: "tail_stress.summary/99", runs: [] }),
    })) as unknown as typeof fetch;
    render(<App />);
    await waitFor(() => expect(screen.getByText(/Could not load runs/)).toBeInTheDocument());
  });

  it("explains an empty index rather than rendering blank", async () => {
    global.fetch = vi.fn(async () => ({
      ok: true, status: 200,
      json: async () => ({ schema_version: "tail_stress.summary/1", runs: [] }),
    })) as unknown as typeof fetch;
    render(<App />);
    await waitFor(() => expect(screen.getByText(/No runs ingested yet/)).toBeInTheDocument());
  });
});
