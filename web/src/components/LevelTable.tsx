import { useMemo, useState } from "react";
import type { MetricName, Summary } from "../types";
import { PCTS } from "../lib/select";
import { int, ms, num, pct } from "../lib/format";
import { download, levelRows, stamp, toCsv, toMarkdown, toReport } from "../lib/export";

/** The table view. Every chart above is also readable here, which is what
 *  discharges the palette's contrast warning and the colour-alone rule. */
export function LevelTable({ summary, metric }: { summary: Summary; metric: MetricName }) {
  const [copied, setCopied] = useState<string | null>(null);

  const rows = useMemo(
    () =>
      summary.levels.map((l) => ({
        level: l.requested_concurrency != null ? `conc ${l.requested_concurrency}`
             : l.requested_rate != null ? `rate ${l.requested_rate}` : l.profile_kind,
        achieved: l.achieved.request_rate_mean,
        ok: l.counts.successful,
        err: l.counts.errored,
        errRate: l.error_rate,
        pcts: PCTS.map((p) => l.metrics?.[metric]?.[p] ?? null),
        attainment: l.slo.attainment,
        goodput: l.slo.goodput_rps,
      })),
    [summary, metric],
  );

  // One serializer for the table, the clipboard and the downloads, so what you
  // copy and what you download can never drift apart.
  const table = useMemo(() => levelRows(summary.levels, metric), [summary, metric]);

  const copy = async (kind: "csv" | "markdown") => {
    const text = kind === "csv" ? toCsv(table) : toMarkdown(table);
    try {
      await navigator.clipboard.writeText(text);
      setCopied(kind);
      setTimeout(() => setCopied(null), 1600);
    } catch {
      setCopied("failed");
    }
  };

  const base = `${summary.scenario_name ?? "run"}-${stamp()}`;
  const saveCsv = () => download(`${base}-levels.csv`, "text/csv", toCsv(table));
  const saveJson = () =>
    download(`${base}-summary.json`, "application/json", JSON.stringify(summary, null, 2));
  const saveReport = () =>
    download(`${base}-report.md`, "text/markdown", toReport(summary, metric));

  return (
    <>
      <div className="controls" style={{ justifyContent: "flex-end" }}>
        <button onClick={() => copy("csv")}>Copy CSV</button>
        <button onClick={() => copy("markdown")}>Copy Markdown</button>
        <span className="sub">·</span>
        <button onClick={saveCsv}>↓ CSV</button>
        <button onClick={saveJson}>↓ JSON</button>
        <button onClick={saveReport} title="Methods, table and caveats, ready to paste">↓ Report</button>
        {copied && <span className="sub">{copied === "failed" ? "clipboard blocked" : `copied ${copied}`}</span>}
      </div>
      <div className="scroll-x">
        <table>
          <thead>
            <tr>
              <th>level</th><th>achieved</th><th>ok</th><th>err</th><th>err %</th>
              {PCTS.map((p) => <th key={p}>{metric} {p}</th>)}
              <th>attain</th><th>goodput</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={i}>
                <td>{r.level}</td>
                <td>{num(r.achieved)}</td>
                <td>{int(r.ok)}</td>
                <td style={{ color: r.err > 0 ? "var(--status-critical)" : undefined }}>{int(r.err)}</td>
                <td style={{ color: (r.errRate ?? 0) > 0.01 ? "var(--status-critical)" : undefined }}>{pct(r.errRate)}</td>
                {r.pcts.map((v, j) => <td key={j}>{ms(v, 1)}</td>)}
                <td>{pct(r.attainment)}</td>
                <td>{num(r.goodput)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}
