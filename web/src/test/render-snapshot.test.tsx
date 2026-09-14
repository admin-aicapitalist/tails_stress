import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import App from "../App";

// Committed copies, so the suite does not depend on a local `tail-stress ingest`.
const RUNS = join(__dirname, "fixtures");
const OUT = process.env.TAIL_STRESS_SNAPSHOT;

/** Dumps the fully-rendered dashboard to a standalone HTML file so the layout
 *  can be eyeballed. Opt-in via TAIL_STRESS_SNAPSHOT so normal runs skip it. */
it.runIf(OUT)("writes a static snapshot of the rendered dashboard", async () => {
  global.fetch = vi.fn(async (url: string) => {
    const name = String(url).split("/runs/")[1];
    return { ok: true, status: 200, json: async () => JSON.parse(readFileSync(join(RUNS, name), "utf8")) };
  }) as unknown as typeof fetch;

  const { container } = render(<App />);
  await waitFor(() => expect(screen.getByText(/Per-level detail/)).toBeInTheDocument());
  // Recharts mounts its SVG on a later tick than the data.
  await new Promise((r) => setTimeout(r, 400));

  const css = readFileSync(join(__dirname, "../theme.css"), "utf8");
  writeFileSync(
    OUT!,
    `<!doctype html><html><head><meta charset="utf-8"><style>${css}</style></head><body>${container.innerHTML}</body></html>`,
  );
});
