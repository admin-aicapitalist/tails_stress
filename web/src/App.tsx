import { useEffect, useMemo, useState } from "react";
import type { IndexEntry, MetricName, Percentile, Summary } from "./types";
import { loadIndex, loadSummary } from "./lib/data";
import { METRICS, PCTS, SERIES_VARS } from "./lib/select";
import { int, num, pct } from "./lib/format";
import { KneeChart } from "./components/KneeChart";
import { SloChart } from "./components/SloChart";
import { OverlayChart } from "./components/OverlayChart";
import { LevelTable } from "./components/LevelTable";
import { Provenance } from "./components/Provenance";
import { Caveats } from "./components/Caveats";
import { LiveConsole } from "./components/LiveConsole";

export default function App() {
  const [entries, setEntries] = useState<IndexEntry[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [summaries, setSummaries] = useState<Record<string, Summary>>({});
  const [metric, setMetric] = useState<MetricName>("ttft_ms");
  const [percentile, setPercentile] = useState<Percentile>("p99");
  const [logY, setLogY] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<"live" | "runs">("live");

  useEffect(() => {
    loadIndex()
      .then((index) => {
        setEntries(index.runs);
        setSelected(index.runs.slice(0, 2).map((r) => r.run_id));
      })
      .catch((e) => setError(String(e.message ?? e)));
  }, []);

  useEffect(() => {
    const missing = selected.filter((id) => !summaries[id]);
    if (missing.length === 0) return;
    Promise.all(
      missing.map((id) => {
        const entry = entries.find((e) => e.run_id === id);
        return entry ? loadSummary(entry.file) : null;
      }),
    )
      .then((loaded) => {
        const next: Record<string, Summary> = {};
        for (const s of loaded) if (s) next[s.run_id] = s;
        setSummaries((prev) => ({ ...prev, ...next }));
      })
      .catch((e) => setError(String(e.message ?? e)));
  }, [selected, entries, summaries]);

  const chosen = useMemo(
    () => selected.map((id) => summaries[id]).filter(Boolean) as Summary[],
    [selected, summaries],
  );
  const primary = chosen[0];

  const toggle = (id: string) =>
    setSelected((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));

  const caveat = METRICS.find((m) => m.key === metric)?.caveat;

  return (
    <div className="app">
      <div className="topbar">
        <div>
          <h1>tail_stress</h1>
          <div className="sub">Tail latency and SLO attainment under load, across runs and targets.</div>
        </div>
        <div className="tabs">
          <button className="tab" aria-pressed={tab === "live"} onClick={() => setTab("live")}>Live console</button>
          <button className="tab" aria-pressed={tab === "runs"} onClick={() => setTab("runs")}>
            Recorded runs <span className="sub">{entries.length}</span>
          </button>
        </div>
      </div>

      {tab === "live" && <LiveConsole />}

      {tab === "runs" && (<>
      {error && <div className="banner"><h3>Could not load recorded runs</h3>{error}</div>}
      <div className="card">
        <header><h2>Runs</h2><span className="sub">select to compare</span></header>
        <div className="runpick" style={{ marginTop: 10 }}>
          {entries.map((e) => {
            const i = selected.indexOf(e.run_id);
            const on = i >= 0;
            return (
              <button key={e.run_id} className="chip" aria-pressed={on}
                onClick={() => toggle(e.run_id)}
                style={on ? { color: SERIES_VARS[i % SERIES_VARS.length] } : undefined}>
                <span className="swatch" style={{ background: on ? SERIES_VARS[i % SERIES_VARS.length] : "var(--border)" }} />
                <span style={{ color: "var(--text-primary)" }}>{e.label ?? e.run_id}</span>
                <span className="sub">{e.n_levels} lvl</span>
              </button>
            );
          })}
          {entries.length === 0 && <div className="empty">No runs ingested yet — run <code>tail-stress ingest</code>.</div>}
        </div>
      </div>

      {primary && (
        <>
          <div className="controls">
            <label htmlFor="metric">metric</label>
            <select id="metric" value={metric} onChange={(e) => setMetric(e.target.value as MetricName)}>
              {METRICS.map((m) => <option key={m.key} value={m.key}>{m.label}</option>)}
            </select>
            <label htmlFor="pct">overlay percentile</label>
            <select id="pct" value={percentile} onChange={(e) => setPercentile(e.target.value as Percentile)}>
              {PCTS.map((p) => <option key={p} value={p}>{p}</option>)}
            </select>
            <button className="toggle" aria-pressed={logY} onClick={() => setLogY((v) => !v)}>log y</button>
            {caveat && <span className="sub">⚠ {caveat}</span>}
          </div>

          <div className="kpis">
            <Kpi label="max rate meeting SLO" value={num(primary.derived.max_rate_meeting_slo.value)} note="req/s" />
            <Kpi label="knee" value={num(primary.derived.knee.value)} note={primary.derived.knee.metric} />
            <Kpi label="tail p99 / p50" value={num(primary.derived.tail_amplification.p99_over_p50)} note="at lowest load" />
            <Kpi label="peak goodput" value={num(primary.derived.max_goodput.value)} note="req/s" />
            <Kpi label="saturated"
              value={primary.derived.saturation.value ? "yes" : "no"}
              note={primary.derived.saturation.error_rate_above_1pct ? "via errors" : "throughput"} />
            <Kpi label="tokens billed"
              value={int(primary.levels.reduce((a, l) => a + (l.tokens.total_total ?? 0), 0))} note="prompt + output" />
          </div>

          <div className="card">
            <header>
              <h2>Latency vs load — {primary.label}</h2>
              <span className="sub">percentile depth, light to dark</span>
            </header>
            <KneeChart summary={primary} metric={metric} logY={logY} />
          </div>

          <div className="card">
            <header>
              <h2>SLO attainment, error rate and goodput</h2>
              <span className="sub">attainment target {pct(primary.derived.attainment_target, 0)}</span>
            </header>
            <SloChart summary={primary} />
          </div>

          {chosen.length > 1 && (
            <div className="card">
              <header><h2>Run comparison</h2><span className="sub">{metric} {percentile}</span></header>
              <OverlayChart summaries={chosen} metric={metric} pct={percentile} logY={logY} />
            </div>
          )}

          <div className="card">
            <header><h2>Per-level detail — {primary.label}</h2></header>
            <LevelTable summary={primary} metric={metric} />
          </div>

          <div className="card">
            <header><h2>Provenance</h2></header>
            <Provenance summary={primary} />
            <Caveats notes={primary.notes} />
          </div>
        </>
      )}
      </>)}
    </div>
  );
}

function Kpi({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="kpi">
      <div className="label">{label}</div>
      <div className="value">{value}</div>
      {note && <div className="note">{note}</div>}
    </div>
  );
}
