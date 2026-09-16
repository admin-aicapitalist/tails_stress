import { useCallback, useEffect, useRef, useState } from "react";
import {
  CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import {
  type AuthMode, type LiveEvent, type LiveStats, type Provider, type ServerConfig,
  PROVIDER_LABELS, endpointPreview, getConfig, startRun, stopRun, streamRun,
} from "../lib/live";
import { int, ms, num, pct } from "../lib/format";
import { PCT_VAR } from "../lib/select";
import { ChartTooltip } from "./Tooltip";
import { Legend } from "./Legend";
import { ScaleGuide } from "./ScaleGuide";
import { download, liveExport, stamp, toCsv } from "../lib/export";

interface Point {
  t: number; p50: number | null; p95: number | null; p99: number | null;
  errorRate: number; rps: number; tokensPerS: number;
}

const BANDS = [
  { key: "p50" as const, color: PCT_VAR.p50 },
  { key: "p95" as const, color: PCT_VAR.p95 },
  { key: "p99" as const, color: PCT_VAR.p99 },
];

export function LiveConsole() {
  const [config, setConfig] = useState<ServerConfig | null>(null);
  const [concurrency, setConcurrency] = useState(4);
  const [duration, setDuration] = useState(30);
  const [promptTokens, setPromptTokens] = useState(256);
  const [outputTokens, setOutputTokens] = useState(512);
  const [model, setModel] = useState("google/gemma-4-26b-a4b-it-maas");
  const [region, setRegion] = useState("global");
  const [temperature, setTemperature] = useState(0);
  const [requestFormat, setRequestFormat] = useState("/chat/completions");
  const [baseUrl, setBaseUrl] = useState("");
  const [provider, setProvider] = useState<Provider>("vertex");
  const [authMode, setAuthMode] = useState<AuthMode>("adc");
  const [apiKey, setApiKey] = useState("");
  const [accountId, setAccountId] = useState("");
  const [advanced, setAdvanced] = useState(false);
  const [showScale, setShowScale] = useState(false);

  const [running, setRunning] = useState(false);
  const [stats, setStats] = useState<LiveStats | null>(null);
  const [series, setSeries] = useState<Point[]>([]);
  const [error, setError] = useState<string | null>(null);
  const abort = useRef<AbortController | null>(null);
  const runId = useRef<string | null>(null);

  useEffect(() => {
    getConfig().then(setConfig).catch((e) => setError(String(e.message ?? e)));
  }, []);

  const onEvent = useCallback((event: LiveEvent) => {
    if (event.type === "error") {
      setError(event.message);
      setRunning(false);
      return;
    }
    if (event.type === "tick" || event.type === "finished") {
      const s = event.stats;
      // A truncated or malformed frame must not take the console down mid-run;
      // the surrounding data is still worth showing.
      if (!s || typeof s.elapsed_s !== "number") {
        if (event.type === "finished") setRunning(false);
        return;
      }
      setStats(s);
      setSeries((prev) => [
        ...prev,
        {
          t: Math.round(s.elapsed_s),
          p50: s.ttft_ms.p50, p95: s.ttft_ms.p95, p99: s.ttft_ms.p99,
          errorRate: s.error_rate * 100, rps: s.rps, tokensPerS: s.output_tokens_per_s,
        },
      ]);
    }
    if (event.type === "finished") setRunning(false);
  }, []);

  const go = async () => {
    setError(null);
    setSeries([]);
    setStats(null);
    setRunning(true);
    try {
      const id = await startRun({
        concurrency, duration_s: duration, prompt_tokens: promptTokens,
        output_tokens: outputTokens, model, region, temperature,
        provider, auth_mode: authMode,
        api_key: authMode === "bearer" ? apiKey : undefined,
        account_id: provider === "cloudflare" ? accountId.trim() : undefined,
        request_format: requestFormat,
        base_url: baseUrl.trim() || undefined,
      });
      runId.current = id;
      abort.current = new AbortController();
      await streamRun(id, onEvent, abort.current.signal);
    } catch (e: any) {
      if (e?.name !== "AbortError") setError(String(e.message ?? e));
    } finally {
      setRunning(false);
    }
  };

  const halt = async () => {
    if (runId.current) await stopRun(runId.current);
    abort.current?.abort();
    setRunning(false);
  };

  const limits = config?.limits;
  const modelNote = config?.models.find((m) => m.id === model)?.note;
  const thinkingStarved = stats?.errors_by_status?.thinking_budget_exhausted ?? 0;
  const p99Undersampled = (stats?.ttft_ms.undersampled ?? []).includes("p99");

  const runParams = {
    model, region, concurrency, duration_s: duration,
    prompt_tokens: promptTokens, output_tokens: outputTokens, temperature,
  };
  const base = `live-${model.split("/").pop()}-${stamp()}`;
  const saveJson = () =>
    stats && download(`${base}.json`, "application/json", liveExport(stats, runParams));
  const saveSeries = () =>
    download(`${base}-series.csv`, "text/csv", toCsv([
      ["elapsed_s", "ttft_p50_ms", "ttft_p95_ms", "ttft_p99_ms", "error_rate_pct", "rps", "output_tokens_per_s"],
      ...series.map((pt) => [pt.t, pt.p50, pt.p95, pt.p99, pt.errorRate, pt.rps, pt.tokensPerS]),
    ]));
  // Mirrors the server's endpoint_for(); shown so the exact URL being driven is
  // never a mystery when a model 404s.
  const effectiveEndpoint = endpointPreview(provider, {
    defaultBaseUrl: config?.default_base_url ?? "",
    region, accountId, baseUrl,
  });

  return (
    <>
      <div className="card">
        <header>
          <h2>Live console</h2>
          <span className="sub">
            exploratory — for publishable numbers use <code>tail-stress run</code>
          </span>
        </header>

        <div className="controls">
          <span className="field">
          <label htmlFor="provider">provider</label>
          <select id="provider" value={provider} disabled={running}
            onChange={(e) => {
              const next = e.target.value as Provider;
              setProvider(next);
              // Each provider authenticates differently by default: Vertex via
              // the service account, Cloudflare always with a caller key.
              setAuthMode(next === "vertex" ? "adc" : "bearer");
              const first = config?.models.find((m) => m.provider === next);
              if (first) setModel(first.id);
            }}>
            {(config?.providers ?? ["vertex"]).map((p) => (
              <option key={p} value={p}>{PROVIDER_LABELS[p] ?? p}</option>
            ))}
          </select>
          </span>

          <span className="field">
          <label htmlFor="model">model</label>
          <select id="model" value={model} disabled={running}
            onChange={(e) => {
              const next = e.target.value;
              setModel(next);
              // Several MaaS models are served only from `global`, and a
              // regional URL for them fails with FAILED_PRECONDITION. Follow
              // the model's known home rather than leaving a broken pairing.
              const info = config?.models.find((m) => m.id === next);
              if (info?.regions?.length && !info.regions.includes(region)) setRegion(info.regions[0]);
            }}>
            {(config?.models ?? []).filter((m) => m.provider === provider).map((m) => (
              <option key={m.id} value={m.id}>{m.id}</option>
            ))}
            {(config?.models ?? []).filter((m) => m.provider === provider).length === 0 && (
              <option value={model}>{model}</option>
            )}
          </select>
          </span>

          {provider === "vertex" && (
            <span className="field">
            <label htmlFor="region">region</label>
            <select id="region" value={region} disabled={running} onChange={(e) => setRegion(e.target.value)}>
              {(config?.regions ?? ["global"]).map((r) => <option key={r} value={r}>{r}</option>)}
            </select>
            </span>
          )}

          {provider === "cloudflare" && (
            <span className="field">
            <label htmlFor="accountId">account id</label>
            <input id="accountId" type="text" value={accountId} disabled={running}
              placeholder="cloudflare account id"
              onChange={(e) => setAccountId(e.target.value)} />
            </span>
          )}

          <NumberField id="concurrency" label="concurrency" value={concurrency} set={setConcurrency}
            min={1} max={limits?.max_concurrency ?? 64} disabled={running} />
          <NumberField id="duration" label="duration (s)" value={duration} set={setDuration}
            min={1} max={limits?.max_duration_s ?? 300} disabled={running} />
          <NumberField id="promptTokens" label="prompt tokens" value={promptTokens} set={setPromptTokens}
            min={1} max={8192} disabled={running} />
          <NumberField id="outputTokens" label="output tokens" value={outputTokens} set={setOutputTokens}
            min={1} max={limits?.max_output_tokens ?? 1024} disabled={running} />

          {!running ? (
            <button className="go" onClick={go} disabled={!config}>▶ Go</button>
          ) : (
            <button className="stop" onClick={halt}>■ Stop</button>
          )}
          {running && <span className="sub pulse">running…</span>}
          {stats && !running && (
            <>
              <button onClick={saveJson} title="Final stats as JSON">↓ JSON</button>
              <button onClick={saveSeries} title="The time series behind the charts">↓ CSV</button>
            </>
          )}
          <button className="toggle" aria-pressed={advanced} disabled={running}
            onClick={() => setAdvanced((v) => !v)}>advanced</button>
          <button className="toggle" aria-pressed={showScale}
            onClick={() => setShowScale((v) => !v)}
            title="What does this concurrency mean in real traffic?">
            how much traffic is this?
          </button>
        </div>

        {advanced && (
          <div className="controls advanced">
            <span className="field">
              <label htmlFor="authMode">auth</label>
              <select id="authMode" value={authMode} disabled={running}
                onChange={(e) => setAuthMode(e.target.value as AuthMode)}>
                <option value="adc">service account (Google only)</option>
                <option value="bearer">API key</option>
                <option value="none">none</option>
              </select>
            </span>

            {authMode === "bearer" && (
              <span className="field grow">
                <label htmlFor="apiKey">API key</label>
                <input id="apiKey" type="password" autoComplete="off" spellCheck={false}
                  className="wide" value={apiKey} disabled={running}
                  placeholder="sk-… / Cloudflare API token"
                  onChange={(e) => setApiKey(e.target.value)} />
              </span>
            )}

            <span className="field">
              <label htmlFor="temperature">temperature</label>
              <input id="temperature" type="number" step="0.1" min={0} max={2} value={temperature}
                disabled={running}
                onChange={(e) => setTemperature(Math.max(0, Math.min(2, Number(e.target.value) || 0)))} />
            </span>

            <span className="field">
              <label htmlFor="requestFormat">request path</label>
              <select id="requestFormat" value={requestFormat} disabled={running}
                onChange={(e) => setRequestFormat(e.target.value)}>
                {(config?.request_formats ?? ["/chat/completions"]).map((f) => (
                  <option key={f} value={f}>{f}</option>
                ))}
              </select>
            </span>

            <span className="field grow">
              <label htmlFor="baseUrl">endpoint override</label>
              <input id="baseUrl" type="text" className="wide" placeholder={config?.default_base_url || "https://…"}
                value={baseUrl} disabled={running} onChange={(e) => setBaseUrl(e.target.value)} />
            </span>
          </div>
        )}

        {showScale && (
          <ScaleGuide latencyMs={stats?.ttft_ms.p50 ?? null} concurrency={concurrency} />
        )}

        {authMode === "bearer" && (
          <p className="sub" style={{ marginTop: 8 }}>
            🔑 Your key is sent over HTTPS with this run, held in server memory for the
            run only, and never written to disk, logs, or the browser's storage.
          </p>
        )}

        {p99Undersampled && stats && (
          <div className="banner">
            <h3>Too few samples for a p99</h3>
            Nearest-rank p99 over {stats.ttft_ms.n} request{stats.ttft_ms.n === 1 ? "" : "s"} is
            just the slowest one wearing a statistical label. It needs roughly 100 to mean
            anything. Raise duration or concurrency — or read p50, which {stats.ttft_ms.n} samples
            does support.
          </div>
        )}

        {modelNote && <p className="sub" style={{ marginTop: 8 }}>{modelNote}</p>}

        {thinkingStarved > 0 && (
          <div className="banner">
            <h3>Raise output tokens</h3>
            {thinkingStarved} request{thinkingStarved === 1 ? "" : "s"} spent the whole
            output budget thinking and returned no content. That is a parameter problem,
            not a broken endpoint — reasoning models need headroom beyond their thinking.
            Try output tokens ≥ 512.
          </div>
        )}
        <p className="sub mono" style={{ marginTop: 4, wordBreak: "break-all" }}>
          {effectiveEndpoint}{requestFormat}
        </p>

        {error && <div className="banner"><h3>Run failed</h3>{error}</div>}
        {config && !config.project_configured && (
          <div className="banner">
            <h3>No project configured</h3>
            The server has no GCP_PROJECT_ID, so there is no default endpoint to drive.
          </div>
        )}

        <div className="kpis">
          <Kpi label="requests" value={int(stats?.total)} note={`${int(stats?.ok)} ok`} />
          <Kpi label="error rate" value={pct(stats?.error_rate)}
            tone={(stats?.error_rate ?? 0) > 0.01 ? "bad" : undefined}
            note={Object.entries(stats?.errors_by_status ?? {}).map(([k, v]) => `${k}×${v}`).join(" ") || "none"} />
          <Kpi label="throughput" value={num(stats?.rps)} note="req/s (10s window)" />
          <Kpi label="output tok/s" value={num(stats?.output_tokens_per_s, 0)}
            note="generation throughput" />
          <Kpi label="TTFT p50" value={ms(stats?.ttft_ms.p50)} />
          <Kpi label="TTFT p99" value={ms(stats?.ttft_ms.p99)}
            note={p99Undersampled ? `⚠ only ${stats?.ttft_ms.n} samples` : "the tail"}
            tone={p99Undersampled ? "bad" : undefined} />
          <Kpi label="output tokens" value={int(stats?.output_tokens_total)} note="billed" />
          {(stats?.reasoning_tokens_total ?? 0) > 0 && (
            <Kpi label="thinking tokens" value={int(stats?.reasoning_tokens_total)}
              note="billed, not returned" />
          )}
        </div>
      </div>

      <div className="card">
        <header>
          <h2>Time to first token, live</h2>
          <span className="sub">percentile depth, light to dark</span>
        </header>
        <Legend items={BANDS.map((b) => ({ label: b.key, color: b.color }))} />
        <ResponsiveContainer width="100%" height={250}>
          <LineChart data={series} margin={{ top: 14, right: 24, bottom: 26, left: 8 }}>
            <CartesianGrid stroke="var(--grid)" strokeDasharray="2 4" vertical={false} />
            <XAxis dataKey="t" type="number" domain={[0, "dataMax"]}
              tick={{ fill: "var(--text-secondary)", fontSize: 11 }} stroke="var(--border)"
              label={{ value: "elapsed (s)", position: "insideBottom", offset: -12,
                       fill: "var(--text-secondary)", fontSize: 11 }} />
            <YAxis width={64} tickCount={6} stroke="var(--border)"
              tick={{ fill: "var(--text-secondary)", fontSize: 11 }}
              tickFormatter={(v: number) => (v >= 1000 ? `${(v / 1000).toFixed(1)}s` : `${Math.round(v)}ms`)} />
            <Tooltip content={<ChartTooltip unit={(v) => ms(v, 1)} />} />
            {BANDS.map((b) => (
              <Line key={b.key} type="monotone" dataKey={b.key} name={b.key} stroke={b.color}
                strokeWidth={2} dot={false} connectNulls isAnimationActive={false} />
            ))}
          </LineChart>
        </ResponsiveContainer>
      </div>

      <div className="card">
        <header>
          <h2>Error rate and throughput, live</h2>
          <span className="sub">separate scales — percent and req/s are not comparable</span>
        </header>

        <h3>Error rate</h3>
        <ResponsiveContainer width="100%" height={160}>
          <LineChart data={series} margin={{ top: 10, right: 24, bottom: 24, left: 8 }}>
            <CartesianGrid stroke="var(--grid)" strokeDasharray="2 4" vertical={false} />
            <XAxis dataKey="t" type="number" domain={[0, "dataMax"]}
              tick={{ fill: "var(--text-secondary)", fontSize: 11 }} stroke="var(--border)"
              label={{ value: "elapsed (s)", position: "insideBottom", offset: -12,
                       fill: "var(--text-secondary)", fontSize: 11 }} />
            {/* Fixed 0-100: a rate is a share, and an auto-scaled percentage axis
                makes 2% errors look like a catastrophe. */}
            <YAxis domain={[0, 100]} ticks={[0, 25, 50, 75, 100]} width={48} stroke="var(--border)"
              tick={{ fill: "var(--text-secondary)", fontSize: 11 }}
              tickFormatter={(v: number) => `${v}%`} />
            <Tooltip content={<ChartTooltip unit={(v) => (v == null ? "—" : `${v.toFixed(1)}%`)} />} />
            <Line type="monotone" dataKey="errorRate" name="error rate" stroke="var(--status-critical)"
              strokeWidth={2} dot={false} isAnimationActive={false} />
          </LineChart>
        </ResponsiveContainer>

        <h3 style={{ marginTop: 10 }}>Throughput</h3>
        <ResponsiveContainer width="100%" height={160}>
          <LineChart data={series} margin={{ top: 10, right: 24, bottom: 24, left: 8 }}>
            <CartesianGrid stroke="var(--grid)" strokeDasharray="2 4" vertical={false} />
            <XAxis dataKey="t" type="number" domain={[0, "dataMax"]}
              tick={{ fill: "var(--text-secondary)", fontSize: 11 }} stroke="var(--border)"
              label={{ value: "elapsed (s)", position: "insideBottom", offset: -12,
                       fill: "var(--text-secondary)", fontSize: 11 }} />
            <YAxis domain={[0, "auto"]} width={48} tickCount={5} stroke="var(--border)"
              tick={{ fill: "var(--text-secondary)", fontSize: 11 }}
              tickFormatter={(v: number) => (v >= 10 ? v.toFixed(0) : v.toFixed(1))}
              label={{ value: "req/s", angle: -90, position: "insideLeft",
                       fill: "var(--text-secondary)", fontSize: 11 }} />
            <Tooltip content={<ChartTooltip unit={(v) => (v == null ? "—" : `${v.toFixed(2)} req/s`)} />} />
            <Line type="monotone" dataKey="rps" name="throughput" stroke="var(--series-3)"
              strokeWidth={2} dot={false} isAnimationActive={false} />
          </LineChart>
        </ResponsiveContainer>

        <h3 style={{ marginTop: 10 }}>Output tokens per second</h3>
        <ResponsiveContainer width="100%" height={160}>
          <LineChart data={series} margin={{ top: 10, right: 24, bottom: 24, left: 8 }}>
            <CartesianGrid stroke="var(--grid)" strokeDasharray="2 4" vertical={false} />
            <XAxis dataKey="t" type="number" domain={[0, "dataMax"]}
              tick={{ fill: "var(--text-secondary)", fontSize: 11 }} stroke="var(--border)"
              label={{ value: "elapsed (s)", position: "insideBottom", offset: -12,
                       fill: "var(--text-secondary)", fontSize: 11 }} />
            <YAxis domain={[0, "auto"]} width={56} tickCount={5} stroke="var(--border)"
              tick={{ fill: "var(--text-secondary)", fontSize: 11 }}
              tickFormatter={(v: number) => (v >= 1000 ? `${(v / 1000).toFixed(1)}k` : v.toFixed(0))}
              label={{ value: "tok/s", angle: -90, position: "insideLeft",
                       fill: "var(--text-secondary)", fontSize: 11 }} />
            <Tooltip content={<ChartTooltip unit={(v) => (v == null ? "—" : `${v.toFixed(0)} tok/s`)} />} />
            <Line type="monotone" dataKey="tokensPerS" name="output tokens/s" stroke="var(--series-2)"
              strokeWidth={2} dot={false} isAnimationActive={false} />
          </LineChart>
        </ResponsiveContainer>

        <p className="sub">
          On a shared-capacity endpoint a rising error rate with flat latency means the
          server is shedding load, not slowing down — read them together. Tokens/s is the
          throughput worth comparing across models: req/s rewards whichever one answers
          most briefly.
        </p>
      </div>
    </>
  );
}

function NumberField({ id, label, value, set, min, max, disabled }: {
  id: string; label: string; value: number; set: (v: number) => void;
  min: number; max: number; disabled: boolean;
}) {
  // Clamped here as well as server-side: the input's own max attribute is
  // advisory, and a typed value must not be able to ask for more load than
  // the server would accept.
  return (
    <span className="field">
      <label htmlFor={id}>{label}</label>
      <input id={id} type="number" min={min} max={max} value={value} disabled={disabled}
        onChange={(e) => set(Math.max(min, Math.min(max, Number(e.target.value) || min)))} />
    </span>
  );
}

function Kpi({ label, value, note, tone }: { label: string; value: string; note?: string; tone?: "bad" }) {
  return (
    <div className="kpi">
      <div className="label">{label}</div>
      <div className="value" style={tone === "bad" ? { color: "var(--status-critical)" } : undefined}>{value}</div>
      {note && <div className="note">{note}</div>}
    </div>
  );
}
