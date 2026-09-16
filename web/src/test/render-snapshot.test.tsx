import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import App from "../App";

// Committed copies, so the suite does not depend on a local `tail-stress ingest`.
const RUNS = join(__dirname, "fixtures");

const CONFIG = {
  version: "0.1.0", project_configured: true,
  default_base_url: "https://aiplatform.googleapis.com/v1beta1/projects/PROJECT/locations/global/endpoints/openapi",
  regions: ["global", "us-central1", "europe-west4"],
  models: [
    { id: "google/gemma-4-26b-a4b-it-maas", provider: "vertex", regions: ["global"], note: "MaaS · shared pool, expect 429s" },
    { id: "qwen/qwen3-next-80b-a3b-instruct-maas", provider: "vertex", regions: ["global"], note: "MaaS · tightest tail observed" },
    { id: "google/gemini-3.8-flash", provider: "vertex", regions: ["global"], note: "first-party · newest workhorse" },
  ],
  providers: ["vertex", "cloudflare", "openai_compatible"],
  request_formats: ["/chat/completions", "/v1/chat/completions"],
  limits: { max_concurrency: 64, max_duration_s: 300, max_output_tokens: 4096 },
  auth: { ok: true, principal: "sa@example.iam.gserviceaccount.com" },
};
const OUT = process.env.TAIL_STRESS_SNAPSHOT;

/** Dumps the fully-rendered dashboard to a standalone HTML file so the layout
 *  can be eyeballed. Opt-in via TAIL_STRESS_SNAPSHOT so normal runs skip it. */
it.runIf(OUT)("writes a static snapshot of the rendered dashboard", async () => {
  global.fetch = vi.fn(async (url: string) => {
    const u = String(url);
    if (u.includes("api/config")) return { ok: true, status: 200, json: async () => CONFIG };
    const name = u.split("/runs/")[1];
    return { ok: true, status: 200, json: async () => JSON.parse(readFileSync(join(RUNS, name), "utf8")) };
  }) as unknown as typeof fetch;

  const { container } = render(<App />);
  await waitFor(() => expect(screen.getByLabelText("region")).toBeInTheDocument());
  // Open the advanced panel so the snapshot covers every control.
  (await screen.findByRole("button", { name: "advanced" })).click();
  // Recharts mounts its SVG on a later tick than the data.
  await new Promise((r) => setTimeout(r, 400));

  const css = readFileSync(join(__dirname, "../theme.css"), "utf8");
  writeFileSync(
    OUT!,
    `<!doctype html><html><head><meta charset="utf-8"><style>${css}</style></head><body>${container.innerHTML}</body></html>`,
  );
});
