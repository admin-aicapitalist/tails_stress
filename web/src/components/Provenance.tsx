import type { Summary } from "../types";
import { shortDate } from "../lib/format";

/** A chart is never separated from the conditions that produced it. */
export function Provenance({ summary }: { summary: Summary }) {
  const p = summary.provenance ?? {};
  const git = p.tail_stress?.git ?? {};
  const gpu = p.gpu ?? {};
  const data = (summary.workload?.data ?? {}) as Record<string, unknown>;

  const rows: [string, string][] = [
    ["run", summary.run_id],
    ["created", shortDate(summary.created_utc)],
    ["model", summary.target.model ?? "—"],
    ["endpoint", summary.target.base_url ?? "—"],
    ["streaming", String(summary.target.stream)],
    ["prompt / output tokens", `${data.prompt_tokens ?? "—"} / ${data.output_tokens ?? "—"}`],
    ["seed", String(summary.workload?.seed ?? "—")],
    ["guidellm", p.guidellm?.version ?? "—"],
    ["tail_stress", `${p.tail_stress?.version ?? "—"}${git.dirty ? " (dirty)" : ""}`],
    ["git", git.short_sha ?? "—"],
    ["host", p.host?.hostname ?? "—"],
    ["gpu", gpu.driver_reachable ? (gpu.gpus ?? []).join(", ") : (gpu.reason ?? "—")],
    ["auth", p.auth?.provider ?? "—"],
    ["secret handling", p.secret_mode ?? "—"],
  ];

  return (
    <div className="prov">
      {rows.map(([k, v]) => (
        <div key={k}><span className="k">{k}</span><span className="v mono">{v}</span></div>
      ))}
    </div>
  );
}
