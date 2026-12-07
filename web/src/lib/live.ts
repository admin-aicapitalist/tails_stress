/** Client for the live console API. */

export interface Limits { max_concurrency: number; max_duration_s: number; max_output_tokens: number }
export type Provider = "vertex" | "cloudflare" | "openai_compatible" | "anthropic_vertex";
export type AuthMode = "adc" | "bearer" | "none" | "secret";

export interface ModelInfo { id: string; provider: Provider; regions: string[]; note?: string }

export const PROVIDER_LABELS: Record<Provider, string> = {
  vertex: "Google Vertex",
  cloudflare: "Cloudflare Workers AI",
  openai_compatible: "OpenAI-compatible",
  anthropic_vertex: "Claude on Vertex",
};

/** Providers whose URL is built from a GCP project id. */
export const NEEDS_PROJECT: Provider[] = ["vertex", "anthropic_vertex"];

/** Mirrors the server's endpoint construction so the UI can show the exact URL
 *  it is about to drive. Kept a pure function so it is testable — the previous
 *  inline regex assumed Vertex's URL shape and produced nonsense for anything else. */
export function endpointPreview(
  provider: Provider,
  opts: { defaultBaseUrl: string; region: string; accountId: string; baseUrl: string; projectId?: string; model?: string },
): string {
  if (opts.baseUrl.trim()) return opts.baseUrl.trim();
  if (provider === "cloudflare") {
    return opts.accountId
      ? `https://api.cloudflare.com/client/v4/accounts/${opts.accountId}/ai/v1`
      : "https://api.cloudflare.com/client/v4/accounts/<account id>/ai/v1";
  }
  if (provider === "openai_compatible") return "(set an endpoint below)";
  // The project typed in Settings wins over the server's default.
  const m = opts.defaultBaseUrl.match(/\/projects\/([^/]+)\//);
  const project = opts.projectId?.trim() || (m ? m[1] : "<project id>");
  if (provider === "anthropic_vertex") {
    const host = opts.region === "global" ? "aiplatform.googleapis.com" : `${opts.region}-aiplatform.googleapis.com`;
    return `https://${host}/v1/projects/${project}/locations/${opts.region}/publishers/anthropic/models/${opts.model ?? "<model>"}:streamRawPredict`;
  }
  return opts.region === "global"
    ? `https://aiplatform.googleapis.com/v1beta1/projects/${project}/locations/global/endpoints/openapi`
    : `https://${opts.region}-aiplatform.googleapis.com/v1beta1/projects/${project}/locations/${opts.region}/endpoints/openapi`;
}

export interface ServerConfig {
  version: string;
  project_configured: boolean;
  default_base_url: string;
  regions: string[];
  models: ModelInfo[];
  providers: Provider[];
  request_formats: string[];
  allowed_secrets?: string[];
  limits: Limits;
  auth: { ok: boolean; principal?: string | null; error?: string };
}

export interface Pcts {
  n: number;
  /** Percentiles this sample size cannot support — see driver.MIN_SAMPLES. */
  undersampled?: string[];
  p50: number | null; p90: number | null; p95: number | null; p99: number | null; max: number | null;
}

export interface LiveStats {
  elapsed_s: number;
  total: number;
  ok: number;
  errored: number;
  error_rate: number;
  rps: number;
  goodput_rps: number;
  output_tokens_per_s: number;
  total_tokens_per_s: number;
  output_tokens_total: number;
  reasoning_tokens_total: number;
  prompt_tokens_total: number;
  errors_by_status: Record<string, number>;
  ttft_ms: Pcts;
  e2e_ms: Pcts;
  itl_ms: Pcts;
}

export interface StartParams {
  concurrency: number;
  duration_s: number;
  prompt_tokens: number;
  output_tokens: number;
  model: string;
  region: string;
  temperature: number;
  provider: Provider;
  auth_mode: AuthMode;
  api_key?: string;
  account_id?: string;
  project_id?: string;
  secret_name?: string;
  base_url?: string;
  request_format?: string;
}

export type LiveEvent =
  | { type: "started"; params: Record<string, unknown>; at: number }
  | { type: "tick"; at: number; stats: LiveStats }
  | { type: "finished"; at: number; stats: LiveStats }
  | { type: "error"; message: string };

export async function getConfig(): Promise<ServerConfig> {
  const res = await fetch("api/config");
  if (!res.ok) throw new Error(`config failed (${res.status})`);
  return res.json();
}

export async function startRun(params: StartParams): Promise<string> {
  const res = await fetch("api/runs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(params),
  });
  if (!res.ok) throw new Error((await res.text()) || `start failed (${res.status})`);
  return (await res.json()).run_id;
}

export async function stopRun(runId: string): Promise<void> {
  await fetch(`api/runs/${runId}/stop`, { method: "POST" });
}

/** Read the SSE stream.
 *
 * Uses fetch + a reader rather than EventSource because EventSource cannot be
 * cancelled cleanly mid-stream and drops the connection's abort signal, which
 * the Stop button needs.
 */
export async function streamRun(
  runId: string,
  onEvent: (e: LiveEvent) => void,
  signal: AbortSignal,
): Promise<void> {
  const res = await fetch(`api/runs/${runId}/events`, { signal });
  if (!res.ok || !res.body) throw new Error(`stream failed (${res.status})`);
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const frames = buffer.split("\n\n");
    buffer = frames.pop() ?? "";
    for (const frame of frames) {
      const line = frame.split("\n").find((l) => l.startsWith("data:"));
      if (!line) continue;
      try {
        onEvent(JSON.parse(line.slice(5).trim()) as LiveEvent);
      } catch {
        /* a partial frame is not worth surfacing */
      }
    }
  }
}
