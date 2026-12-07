# tail_stress — technical specification

Version 0.1.0 · GuideLLM 0.7.3 · this document describes what is built and
measured, not what is planned.

---

## 1. Problem

Latency benchmarks for LLM endpoints are usually reported as a median under
unstated load, with the failure rate omitted. That hides the two things that
actually determine whether a system holds up in production: what the **tail**
does as concurrency rises, and whether degradation arrives as **latency** or as
**rejection**. Those have different causes and different fixes, and a p50 cannot
distinguish them.

A typical single-request latency harness measures one request at a
time — `time.perf_counter()` around each call, p50 and p95, no p99, no
concurrency. `tail_stress` is the load-side counterpart.

### Non-goals

- Not a replacement for GuideLLM. GuideLLM generates the load; this makes its
  output reproducible and comparable.
- Not a model-quality evaluator. Nothing here scores outputs.
- Not a distributed load generator. One process, one machine; hyperscale
  traffic is explicitly out of range (§7).
- Not a monitoring system. Runs are experiments, not continuous probes.

---

## 2. Architecture

Two instruments over one data contract.

```
                 ┌──────────────────────────────────────────┐
  BATCH          │  tail-stress run <scenario.yaml>         │
  (rigorous)     │    config → flags → GuideLLM subprocess  │
                 │    → benchmarks.json → reader → analyze  │
                 │    → summary.json  (the contract)        │
                 └──────────────────┬───────────────────────┘
                                    │  ingest (redacts)
                                    ▼
                 ┌──────────────────────────────────────────┐
                 │  Dashboard (static): recorded runs,       │
                 │  knee curves, SLO panel, comparison       │
                 └──────────────────────────────────────────┘
                 ┌──────────────────────────────────────────┐
  LIVE           │  FastAPI + async driver → SSE → browser   │
  (exploratory)  │    per-request outcomes, stop on demand   │
                 └──────────────────────────────────────────┘
```

**Why two instruments.** A batch tool owns its process, writes a report at the
end, and is built for a complete measured run — it cannot stream per-request
outcomes or stop on command. A live console needs exactly that. Rather than
compromise either, they are separate and labelled: the UI states that
publishable numbers come from `tail-stress run`. Conflating them would put
exploratory numbers into writeups.

### Module map (5,259 lines Python, 2,413 TypeScript)

| Module | Lines | Responsibility |
|---|---|---|
| `config.py` | 354 | Scenario dataclasses, YAML load, `${ENV}` expansion, validation |
| `flags.py` | 275 | Scenario → GuideLLM invocation; secret placement; redaction |
| `reader.py` | 258 | **The only module coupled to GuideLLM's schema** |
| `runner.py` | 220 | Run directory, subprocess execution, split sweeps |
| `auth.py` | 190 | Token providers; expiry probing |
| `analyze.py` | 182 | Normalized `summary.json` |
| `derive.py` | 176 | Knee, SLO capacity, tail amplification, saturation |
| `compare.py` | 155 | Cross-run alignment with incomparability guards |
| `provenance.py` | 141 | Versions, git SHA, host, GPU, auth |
| `doctor.py` | 138 | Preflight; spends nothing |
| `duration.py` | 130 | Run projection; token-lifetime and cost budgets |
| `slo.py` | 108 | SLO attainment and goodput, computed here (§4.3) |
| `redact.py` | 65 | Strip identifiers before publication |
| `cli.py` | 290 | Subcommands, including `decay` |
| `server/app.py` | 534 | REST + SSE + static serving |
| `server/driver.py` | 530 | Async load driver, SSE events, the live decay walk |
| `server/wire.py` | 256 | Per-provider request bodies, auth headers, SSE parsing |
| `server/store.py` | 255 | Run persistence (GCS or memory) |
| `server/decay.py` | 238 | Survival curve and its refusals — **network-free by design** |
| `server/corpus.py` | 206 | Segmented prompts; caller-supplied JSONL |
| `server/workload.py` | 156 | Arrival schedules, phases, prefix choice |
| `server/scheduled.py` | 130 | Unattended runs |
| `server/secrets.py` | 87 | Secret Manager reads, allowlisted |
| `server/auth.py` | 87 | Token providers |

**Version insulation.** Everything downstream of `reader.py` consumes
`RawBenchmark`, never GuideLLM types. A GuideLLM upgrade is a one-file change
rather than a silent change in what a published chart means. A test asserts the
stdlib JSON path and GuideLLM's own `GenerativeBenchmarksReport.load_file`
produce identical results — that test is what catches schema drift.

---

## 3. Measurement methodology

### 3.1 Definitions

All latencies in **milliseconds**, all rates in **req/s**. A missing value is
`null`, never `0.0`.

| Metric | Definition |
|---|---|
| `ttft_ms` | Request start → first token of **any** kind, including reasoning tokens |
| `itl_ms` | Mean gap between subsequent content chunks |
| `tpot_ms` | GuideLLM's time-per-output-token; **includes the first-token wait** |
| `e2e_ms` | Request start → final chunk (GuideLLM's "Request Latency") |
| `output_tokens_per_s` | Generation throughput over a 10s rolling window |
| `total_tokens_per_s` | Prompt + output tokens processed |

### 3.2 Inherited caveats

These ship in `summary.notes` and render beside every chart, because a number is
only quotable if its definition is.

- **`tpot_ms` differs from the common industry definition** — it includes the
  first-token wait ([guidellm#1144]).
- **`itl_ms` is a per-request average, not a per-interval distribution**
  ([guidellm#1145]) — so its percentiles are percentiles *of request means* and
  understate true inter-token jitter. Not comparable to another tool's ITL
  without restating the definition.
- **Warmup metrics do not exclude occluded events** ([guidellm#1078]) — treat
  the lowest-load level with corresponding caution.
- **`request_latency` is reported in seconds** while every neighbouring latency
  is milliseconds. `reader.py` scales it; a test pins the conversion.

### 3.3 SLO attainment is computed here, not inherited

GuideLLM 0.7.3 ships **no SLO implementation**. A word-boundary grep over the
installed package finds exactly one occurrence of the term — a docstring in
`schemas/statistics.py` noting that per-status statistics *enable* SLO
validation — and no `attainment` or `goodput` anywhere. The upstream
`service_level_objectives` guide documents an unreleased main-branch feature;
the released package rejects `metrics.generative.slo` with
`Extra inputs are not permitted`.
So `tail_stress` derives attainment from the retained per-request records and
states the rule rather than inheriting an unstated one:

> A request **conforms** if it succeeded and met every configured objective
> (`ttft_ms`, `tpot_ms`, `e2el_ms`).
> `attainment = conforming / (successful + errored)`.
> `goodput = conforming / wall-clock duration`.

**Errored requests count against attainment** — on a throttled endpoint that is
the entire point; a 429 is a failure to serve. **Incomplete requests are
excluded** — those were cut off by our own `max_duration`, not by the server,
and charging them to the endpoint would make attainment a function of how long
we chose to run.

### 3.4 Derived quantities

Each is a **stated convention, not a physical constant**, and each records the
`method` string that produced it so a reader can disagree with the rule rather
than reverse-engineer it.

- `knee` — highest achieved rate at which the chosen percentile stays within
  `factor × baseline` (default 2×, baseline = lowest-load level). When no level
  exceeds the threshold, returns `null` with a method string saying so, rather
  than reporting the top rate as if a knee had been found.
- `max_rate_meeting_slo` — scanned from highest load downward, so one noisy dip
  at low load does not truncate the answer.
- `tail_amplification` — p99/p50 and p999/p50 at the lowest load, isolating
  inherent variance from anything queueing adds.
- `saturation` — reports throughput regression and >1% error rate
  **separately**, because on a shared-capacity endpoint the second fires without
  the first and means something entirely different.

---

## 4. Data contract — `tail_stress.summary/1`

The dashboard reads only this. Nothing downstream parses GuideLLM internals.

```jsonc
{
  "schema_version": "tail_stress.summary/1",
  "run_id": "<utc>__<scenario>__<git sha7>",
  "target": { "kind", "base_url", "model", "request_format", "stream" },
  "workload": { "data", "tokenizer", "seed" },
  "slo": { "ttft_ms", "tpot_ms", "e2el_ms", "attainment_target" },
  "provenance": { /* versions, git sha + dirty, host, GPU, auth, estimate */ },
  "levels": [{
    "index", "profile_kind", "requested_rate", "requested_concurrency",
    "counts": { "successful", "errored", "incomplete", "total" },
    "error_rate",
    "achieved": { "request_rate_mean", "concurrency_mean", ... },
    "tokens":   { "prompt_total", "output_total", ... },
    "metrics":  { "ttft_ms": {mean,median,std_dev,min,max,p50..p999}, ... },
    "slo":      { "attainment", "goodput_rps", "conforming", "considered",
                  "excluded_incomplete", "definition" }
  }],
  "derived": { "knee", "max_rate_meeting_slo", "tail_amplification", ... },
  "notes": [ /* the §3.2 caveats, verbatim */ ]
}
```

Compatibility: additive within `1.x`; the dashboard **refuses** a major mismatch
with a visible error rather than rendering wrong numbers.

---

## 5. Security model

**Credentials never reach `argv`.** An `api_key` on a command line is
world-readable through `/proc/*/cmdline`. The resolved spec — token included —
is written to a file created with `O_CREAT|O_EXCL, 0o600` inside a `0o700`
directory, passed as `guidellm run -c <path>`, and unlinked in a `finally`.
*Verified: a sentinel token appeared in 0 of 81 sampled process cmdlines during
a real run.* Only a redacted copy persists; `provenance.json` records which mode
was used. GuideLLM exposes no env var for a backend key, so the fallback ladder
is scenario-file → argv with a loud warning.

**Publication redacts by default.** `ingest` means publish, so it strips the GCP
project ID, hostname, operator account and absolute home paths; `--no-redact`
keeps full provenance for local reproducibility. Measurements are untouched — a
redacted dashboard is visually identical.

**Access control is IAP.** The service is `--no-allow-unauthenticated` with
`run.invoker` held solely by IAP's service agent, so the only route in is a
signed-in, authorised human. Access is granted per-email via
`roles/iap.httpsResourceAccessor`. Note that `roles/owner` **excludes** IAP
access — an explicit grant is required even for the project owner.

**Load caps are server-side**, in the request schema rather than the form, so a
hand-rolled POST cannot exceed them: concurrency ≤ 64, duration ≤ 300s, output
tokens ≤ 4096, region validated against an allowlist.

**Console credentials are per run and opt-in to keep.** Target settings (provider,
GCP project id, Cloudflare account id, endpoint override, auth mode) come from the
UI with each run; the server's `GCP_PROJECT_ID` is only a default. Project and
account ids are validated before being spliced into a URL path. A caller-supplied
API key lives in server memory for one run and is never logged, stored or echoed;
in the browser it reaches `localStorage` only if the user ticks "remember key on
this device". A Google ADC token is sent only to `*.googleapis.com` hosts, so
pointing the endpoint override elsewhere cannot leak it.

---

## 6. Credential lifetime

GuideLLM reads `api_key` once at process start and cannot rotate it
([guidellm#1104]); a GCP access token lasts ~1 hour. Three mechanisms:

1. Token minted immediately before `Popen`, never at config-load time.
2. `duration.check_token_budget` projects the run and **refuses to start** one
   that cannot finish, naming the fixes rather than failing at level 7 of 10.
3. `load.split: always` gives each level its own process and fresh token, so run
   length stops being bounded by credential lifetime.

The live console sidesteps this entirely: Cloud Run's metadata server supplies a
token per request and refreshes itself.

---

## 7. Operational envelope

| Property | Value |
|---|---|
| Runtime | Cloud Run, 1 vCPU / 1 GiB, scale-to-zero, max 3 instances |
| Request timeout | 900s (SSE streams run to 300s) |
| Image | Two-stage; Node build → Python slim. **Never installs GuideLLM** |
| Concurrency ceiling | 64 streams — Large-SaaS scale; hyperscale is out of range |
| Cost model | Per-token on MaaS. `--dry-run` projects request and token counts before spending |

---

## 8. Validation

**277 Python tests, 43 dashboard tests.** The Python suite runs **without
GuideLLM installed** — the analyzer's default path is plain `json` — so CI and a
plain checkout never pay for the transformers/tokenizers tree.

What the suite actually pins, beyond coverage:

- **Cross-reader agreement.** The stdlib reader and GuideLLM's own loader must
  produce identical `RawBenchmark`s. This catches an upgrade changing the report
  shape.
- **Unit conversion.** `request_latency` seconds → ms, and variance scaling by
  the square of the factor.
- **Null propagation.** A missing metric yields `null` plus a note, never `0.0`.
- **Secret containment.** A sentinel token appears in no emitted artifact under
  scenario-file mode; the file is `0600` and unlinked.
- **Fixture minimality.** Fixtures are trimmed to the fields `reader.py`
  declares, which doubles as a standing assertion that nothing downstream
  depends on a field never named.
- **Incomparability guards.** Runs differing in model, workload or SLO produce a
  visible warning rather than a clean-looking table of meaningless deltas.
- **Refusals in the decay probe.** Each of its four guards is pinned by a test
  written against the run that defeated it: a failed write voids its gap and
  skips its wait, a curve with holes yields no knee, a rejected probe cannot
  invent a miss, and a sub-floor read is not a miss. The decay suite is
  network-free — sender and clock are injected, so a grid spanning an hour runs
  in milliseconds.

Fixtures are generated from GuideLLM's own mock server at known TTFT/ITL, so
assertions are meaningful rather than tautological: configured 120ms/15ms
produced measured 122.8ms/15.26ms.

---

## 9. Findings to date

Reproducible with this harness; every figure below came out of it.

**Gemma 4 MaaS rejections are shared-pool capacity, not project quota.** A
control model in the same project at the same load and minute returned 0% errors
while Gemma returned 54.5%. The error rate does not scale with offered load
(42.9% at concurrency 1, 41.5% at concurrency 4), and the same scenario measured
42–58% errors one day and 0% the next. The error body carries no quota metadata
and no Vertex quota metric on the project has a limit set. Raising a quota would
change nothing.

**Tail behaviour separates models that look equivalent at the median.** At
concurrency 4, 256/64: Gemma p50 547ms / p99 6974ms (**12.7×**); qwen3-next p50
896ms / p99 1493ms (**1.7×**). Gemma is the fastest to first token and the least
predictable.

**Request rate hides generation throughput.** qwen3-next and gpt-oss-20b sit
within 4% on req/s (0.949 vs 0.916) and nearly **6× apart** on output tokens/s
(27.4 vs 161.1). req/s rewards whichever model answers most briefly.

**Reasoning models need output headroom.** Gemini 3 streams no reasoning deltas
— thinking appears only in the final `usage` block — so a small budget goes
entirely on thought and returns nothing. `gemini-3.7-flash` at
`output_tokens=64` returned empty 28.6% of the time; at 512, never. The harness
names this `thinking_budget_exhausted` rather than filing it as a server error.

---

## 10. Cache-aware workloads

Three capabilities added for serving-performance work, where the question is not
"how fast is this endpoint" but "how fast is it at our real arrival rate and our
real cache hit rate".

**Open-loop arrivals.** `sleep(); call` cannot overload anything — when the
server slows the client waits, so offered load silently becomes whatever the
server permits and the measurement describes the server's throttling rather than
its latency. Arrival times are generated before the run and fire on schedule.
Poisson gaps come from exponential inter-arrival times, so bursts emerge from
the process instead of being imposed.

**Phase programs.** A run is a sequence of `warm | steady | ramp | burst | idle |
recovery` phases. `idle` sends nothing at all and is first-class, because "how
long can a prefix sit before the next request pays a cold miss" cannot be asked
without a gap. Warm phases are generated but excluded from reporting.

**Prefix reuse.** Two knobs: `rho`, the probability a request reuses a hot
prefix, and `k`, how many are in rotation. `rho=1, k=1` is every request
byte-identical — maximally cache-friendly and the least informative point in the
space. Intended and observed hit rates are both recorded; a cell where they
disagree is **invalid**, not merely surprising, which is the guard against
measuring an uncached arm and reporting it as a cached one.

Prompts are segmented — `[tools][stable_system][org_context][session_context]
[turn_tail]` — with the cache breakpoint after the last *shared* segment. That
placement is the whole game: a breakpoint after the varying tail writes a new
entry per request and reads none, which looks identical to "caching does not
help here" while meaning "caching was never exercised". Corpora are generated at
a requested size or loaded from a JSONL file the caller controls; there is no
dependency on any observability vendor.

Provider differences that are not cosmetic:

| | Anthropic | OpenAI |
|---|---|---|
| Caching | explicit `cache_control` on the last shared block, sent as a **block list** | implicit prefix caching, no marker |
| Auth | `x-api-key` first-party, Google bearer on Vertex | bearer |
| Usage | `cache_read_input_tokens` on `message_start` | `prompt_tokens_details.cached_tokens`, only if `stream_options` asks |
| Stream | `event:`-typed SSE | `data:` chunks |

Flattening Anthropic content to a string drops the marker silently, leaving the
arm fully uncached while looking configured — a test asserts the block list
survives. A prompt whose prefix falls below the provider's cacheable minimum
(commonly 512-4096 tokens) simply never caches; that is reported as a property
of the prompt, not as a caching failure.

### 10.1 The cache-decay probe

A separate mode, because it is the opposite of a load test. The documented TTL
is a promise about the mechanism; what a service needs is narrower — *after my
traffic goes quiet for Δ, does the next request still read from cache?* Load
cannot answer it, since a cache read refreshes the entry's timer and continuous
traffic under the TTL keeps a five-minute entry alive indefinitely.

Per gap: **write the entry → idle for Δ with no traffic at all → send exactly
one request → read `cache_read` on that response.** One request, because the
first post-idle request is the only one that can observe the cold state: if it
misses it also rewrites the entry, so every request after it hits. Each gap gets
its own prefix, or every probe would measure an entry the previous probe just
refreshed — the schedule rather than the cache.

The output is a survival curve, and the knee in it is the real TTL for this
workload. Four rules keep it from reporting one it did not measure:

| rule | what it prevents |
|---|---|
| A failed request and an unobservable one are counted apart | a run where most probes were rejected looking like a provider that reports no cache usage — the first is a broken experiment, the second a finding |
| A gap whose **write** failed is void, and its wait is skipped | scoring a miss against an entry that was never created, and spending an hour to do it |
| A curve with holes yields no knee | reading a miss at 300s as an expiry when 120s and 240s never ran |
| A hit must clear `min_read_tokens` (default 256) | four incidentally-cached tokens against a 7,500-token prefix defining the knee |

Sub-floor reads are counted separately from misses (`probes_below_floor`),
because they mean opposite things: a miss says the entry expired, a four-token
read says it was never legible. A grid made entirely of the second reports **no
measurement**, not "the cache never survived".

Driven by `tail-stress decay` or `POST /api/decay`; both refuse a grid that is
unsorted, negative, or over the six-hour cap, and print the cost before spending
it. `--dry-run` prices a grid without sending anything.

## 11. Known limitations

- Single-turn synthetic text only; multi-turn concurrency is incomplete upstream
  ([guidellm#1082]).
- `vllm-local.yaml` ships as configuration and is **untested** — no usable GPU
  driver was available when it was written.
- An in-flight request is not killed when its duration elapses, so a 20s run can
  take 80s against a slow model. Killing mid-request would corrupt the sample.
- Chunked sweep interpolation is a reimplementation, not GuideLLM's own; runs
  record `interpolation: linear_endpoints_v1` and `compare` warns when a chunked
  run is compared against a native one.
- The decay probe measures *observed* survival: an entry can be evicted early
  under memory pressure, so a knee is a lower bound on the mechanism and an
  upper bound on what traffic can rely on.
- A decay grid needs an arm with a near-zero rejection rate — one rejected probe
  voids the gap it was measuring, and no retry preserves the experiment, since a
  retry after a miss reads the entry the miss just rewrote.
- Cost is reported in tokens, not currency — `summary.levels[].tokens` records
  totals so spend is computable against current pricing.

[guidellm#1078]: https://github.com/vllm-project/guidellm/issues/1078
[guidellm#1082]: https://github.com/vllm-project/guidellm/issues/1082
[guidellm#1104]: https://github.com/vllm-project/guidellm/issues/1104
[guidellm#1144]: https://github.com/vllm-project/guidellm/issues/1144
[guidellm#1145]: https://github.com/vllm-project/guidellm/issues/1145
