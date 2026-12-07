# tail_stress

Tail-latency stress harness over [GuideLLM](https://github.com/vllm-project/guidellm),
with a static comparison dashboard.

Most LLM latency numbers are a median, taken one request at a time, with the error rate
left out. That tells you how fast an endpoint is when nothing else is happening. This
tool measures the rest: it pushes an OpenAI-compatible endpoint from idle to saturation
and records where the **tail** breaks, where SLO attainment collapses, and whether the
cause was latency or rejection.

GuideLLM generates the load. This repo makes the results reproducible, comparable across
runs and targets, and publishable.

**[Technical specification →](docs/SPEC.md)** — architecture, measurement
methodology, data contract, security model, validation strategy, and the
findings to date.

It has two parts:

- **Live console** (web UI). Pick a provider and model, set concurrency and duration,
  press Go, and watch TTFT percentiles, error rate and throughput update while the load
  runs. Targets and credentials are configured in the UI.
- **Batch CLI** (`tail-stress run`). Reproducible GuideLLM sweeps from a YAML scenario,
  a normalized `summary.json`, and a static dashboard for comparing runs.

![Live console driving Gemma 4 on Vertex: settings panel, endpoint, and live KPIs](docs/images/live-console.png)

## Requirements

Python 3.12+ with [uv](https://docs.astral.sh/uv/), and Node 18.18+ with npm. Cloud
targets also need the matching account (Google Cloud for Vertex, Cloudflare for Workers
AI). Nothing here needs a GPU.

## Install

```bash
uv sync                 # analyzer, live console server, tests
uv sync --group bench   # adds guidellm (heavy: transformers/tokenizers)
cd web && npm install   # dashboard
```

`guidellm` lives in its own dependency group deliberately: the analyzer and the whole
test suite run without it, so CI and a plain checkout never pay for that tree.

## Quickstart: no GPU, no cloud, no cost

GuideLLM ships a configurable mock server, so the whole thing runs offline:

```bash
uv sync --group bench
make mock-up        # mock LLM on :8010 (ttft 120ms, itl 15ms, 64 output tokens)
make run-mock       # batch sweep at concurrency 1, 2, 4, 8
make ingest         # publish the results to the dashboard
make app            # build the UI and serve everything on http://localhost:8090
```

Open <http://localhost:8090>. **Recorded runs** shows the sweep you just made. In
**Live console**, open **settings**, set:

| field | value |
|---|---|
| provider | OpenAI-compatible |
| auth | none |
| request path | `/v1/chat/completions` |
| endpoint override | `http://127.0.0.1:8010` |

Then press **Go**. TTFT should sit near 120 ms with no errors. The mock's latencies are
known by construction, so this checks the measurement, not just that the page loads.
`make mock-down` stops the mock.

## Running on a remote machine

Run the app on a server or workstation and use it from your laptop through an SSH
tunnel. The app keeps listening on loopback only, so nothing is exposed to the network.

On the remote machine, start it inside `tmux` so it survives the SSH session ending:

```bash
tmux new -s tail-stress
make app                    # add `make mock-up` first if you want the offline mock
# detach: Ctrl-b then d    reattach later: tmux attach -t tail-stress
```

On your laptop:

```bash
ssh -N -L 8090:127.0.0.1:8090 you@remote-host
```

Then open <http://localhost:8090> on the laptop. To start it and forward the port in one
step: `ssh -t -L 8090:127.0.0.1:8090 you@remote-host 'cd tail_stress && make app'`.

Do not set `APP_HOST=0.0.0.0` on a shared network. Run this way, the console has **no
login**: anyone who can reach the port can start load runs with the server's Google
credentials. The hosted way to share it is the Cloud Run deploy, which sits behind IAP
(see Deploying).

## Settings and credentials in the UI

Everything a run needs can be set in the console's **settings** panel. No environment
variables or config files are needed.

| setting | used for |
|---|---|
| provider, model, region | which endpoint to drive |
| GCP project id | Vertex and Claude-on-Vertex URLs. Overrides the server's `GCP_PROJECT_ID` |
| account id | Cloudflare Workers AI |
| endpoint override | any OpenAI-compatible server (vLLM, a mock, another provider) |
| auth | `Google credentials (ADC)`, `API key`, `Secret Manager` or `none` |
| API key | sent with the run only. Masked in the form |

**What is stored where:**

- Non-secret settings are saved in the browser's `localStorage`, so they survive a
  reload.
- The **API key is not saved** unless you tick **remember key on this device**. Unticking
  the box deletes it. **clear saved settings** wipes everything this app stored in the
  browser.
- On the server, the key exists only in memory for the life of one run. It is never
  written to disk or logs, never echoed back in responses or the event stream, and
  error text is scrubbed of it.
- `Google credentials (ADC)` uses the server's Application Default Credentials. Locally
  that means `gcloud auth application-default login`; on Cloud Run, the service account.
  A Google token is **only ever sent to `*.googleapis.com`**. With ADC selected against
  any other host, the request goes unauthenticated.
- Project ids and Cloudflare account ids are validated before they are put into a URL.

The server still enforces caps on concurrency, duration and output tokens, so a browser
cannot run up an unbounded bill on a metered endpoint.

## Benchmarking Gemma 4 on Google MaaS

```bash
gcloud auth login
gcloud config set project <PROJECT_ID>
gcloud services enable aiplatform.googleapis.com
# enable Gemma 4 in Model Garden first — MaaS models need accepting

make doctor-gemma   # preflight: auth, TTL, cost projection, live streaming probe. Spends nothing.
make run-gemma
```

Three things about this target were established empirically and are baked into
`scenarios/gemma4-maas.yaml`:

- The model id is `google/gemma-4-26b-a4b-it-maas`, and it is **only** served from the
  **global** endpoint. A regional URL returns `FAILED_PRECONDITION`.
- The base URL ends in `/endpoints/openapi`, and the real route is `/chat/completions`.
  `/v1/chat/completions` 404s. GuideLLM's `request_format` is a closed enum, so the enum
  value is kept and remapped onto the true path with `target.api_routes`.
- There is no `/health` route, so `target.validate_backend: false`. `doctor`'s streaming
  probe is the stronger check anyway — it asserts *frames > 1*, not merely HTTP 200,
  because a buffered 200 would make TTFT and ITL meaningless.

### What we measured, and why it is not a latency story

Four concurrency levels, 30 s each, 256 prompt / 128 output tokens:

| concurrency | achieved req/s | ok | errored | error rate | TTFT p50 | TTFT p99 | attainment |
|---|---|---|---|---|---|---|---|
| 1 | 0.20 | 7 | 6 | 46.2% | 466 ms | 2.81 s | 38.5% |
| 2 | 0.50 | 16 | 19 | 52.8% | 357 ms | 2.39 s | 42.9% |
| 4 | 0.73 | 23 | 32 | 55.2% | 401 ms | 4.84 s | 32.7% |
| 8 | 1.40 | 43 | 69 | 58.0% | 363 ms | 4.92 s | 33.0% |

**TTFT p50 is flat.** Served requests stay fast from idle to the top of the range, while
the rejection rate climbs from 46% to 58%. Gemma 4 MaaS sheds load rather than queueing
it, so attainment collapses through HTTP 429s, not through latency. That is why
`derived.saturation` reports `throughput_regressed: false` alongside
`error_rate_above_1pct: true`, and why no knee is found: there is no knee to find when
the endpoint refuses work instead of slowing down.

Note the 46% error rate at **concurrency 1, with no load at all**. Anyone quoting a
latency figure from this endpoint without the error rate beside it is reporting the
latency of the requests that happened to get through.

### It is shared capacity, not your quota

Three independent checks, all reproducible with this harness:

- **A control model, same project, same minute, same load.** `gemini-2.5-flash` returned
  47/47 with **0% errors** while `gemma-4-26b-a4b-it-maas` returned 54.5% errors. Same
  code, same credentials — so it is not the project, the network, or the harness.
- **The error rate does not scale with offered load.** 42.9% at concurrency 1, 41.5% at
  concurrency 4. A per-project rate limit rises as you push; a shared pool does not care
  what you do.
- **It changes between days.** The same Gemma scenario measured 42-54% errors one day and
  **0% the next**. Capacity, not policy.

The error body says `"The request queue is full."` with no quota metadata, and none of
the project's Vertex quota metrics have a limit set — a real quota violation says
`Quota exceeded for quota metric ...`. Raising a quota would change nothing; Provisioned
Throughput or self-deployment would.

## Tokens per second, not requests per second

Request rate conflates speed with how long the answers happen to be, so a terse
model looks faster than a verbose one at equal capacity. Measured at concurrency
4, 256 in / 256 out, same minute:

| model | req/s | output tok/s |
|---|---|---|
| `qwen3-next-80b-a3b` | 0.949 | 27.4 |
| `gpt-oss-20b` | 0.916 | **161.1** |
| `gemma-4-26b-a4b` | 0.2 | 4.9 |

qwen and gpt-oss sit within 4% of each other on req/s and nearly 6x apart on
generation throughput. The console reports both, plus total tokens/s including
prompt tokens — what the endpoint actually processed rather than what it
returned.

## Same model, two providers

`gemma-4-26b-a4b` and `gpt-oss-20b` are served by both Vertex MaaS and Cloudflare
Workers AI, which allows a comparison of *providers* rather than of models.
Concurrency 3, 25s, 256 in / 512 out, both measured within the same few minutes
from a European client:

| model | provider | ok | TTFT p50 | TTFT p99 | p99/p50 | output tok/s |
|---|---|---|---|---|---|---|
| gemma-4-26b-a4b | Cloudflare | 22 | **339 ms** | 8161 ms | 24.1x | **63.4** |
| gemma-4-26b-a4b | Vertex MaaS | 13 | 655 ms | 20681 ms | 31.6x | 7.0 |
| gpt-oss-20b | Cloudflare | 56 | **211 ms** | 6120 ms | 28.9x | 155.4 |
| gpt-oss-20b | Vertex MaaS | 48 | 577 ms | **1293 ms** | **2.2x** | 143.7 |

Cloudflare reaches first token roughly twice as fast on both, and generates
**nine times faster** on Gemma — 63 against 7 output tokens/s. But on
`gpt-oss-20b` the ordering reverses at the tail: Vertex's p99 is 1293 ms against
Cloudflare's 6120 ms. Faster at the median, worse at the tail is exactly the
trade a p50-only benchmark cannot show, and which of the two you want depends
entirely on whether your users feel the median or the tail.

**Read these numbers with their sample size.** A nearest-rank p99 over 13
requests *is* the slowest request; it needs roughly 100 before it means anything.
The Gemma rows above are undersampled at p99 and are honest only as "the worst of
n". The live console now refuses to let this pass silently: percentiles carry an
`undersampled` list and the UI says so next to the number. Only the p50 column
above is well supported throughout.

## Which MaaS models were reachable

Availability is per-project and the ids are not discoverable without a quota-project
header, so this was established by probing. Reachable from the **global** endpoint:
`google/gemma-4-26b-a4b-it-maas`, `qwen/qwen3-next-80b-a3b-instruct-maas`,
`openai/gpt-oss-20b-maas`, `openai/gpt-oss-120b-maas`. Returning 404: llama, mistral,
deepseek, jamba. Gemini 3 is **global-only**, which inverts the Gemini 2.x rule — every
`gemini-3.*` id 404s on `us-central1`. The ids are not guessable either:
`gemini-3.1-pro` 404s while `gemini-3.1-pro-preview` works, and the Flash line
is versioned 3.6 / 3.7 / 3.8 rather than a plain `gemini-3-flash`. Probe before
hardcoding.

**Reasoning models need output headroom.** Gemini 3 reports thinking only in the
final `usage` block — it streams no reasoning deltas at all, unlike gpt-oss — so
a small budget silently goes entirely on thought and returns no content.
Measured on `gemini-3.7-flash`: `output_tokens=64` gave 28.6% empty responses,
`output_tokens=512` gave 0%. The console therefore defaults to **512** output
tokens with a ceiling of 4096 — a default that silently breaks reasoning models
is a worse trade than one that bills a few more tokens. The harness names that case
`thinking_budget_exhausted` rather than filing it as a server error, because the
fix is a parameter, not the endpoint. Note also that TTFT for these models
*includes* thinking time, so it rises as you give them more budget.

Concurrency 4, 25s, 256 in / 64 out, all on the global endpoint on the same day:

| model | errors | TTFT p50 | TTFT p99 | p99/p50 |
|---|---|---|---|---|
| `gemma-4-26b-a4b` | 0% | **547 ms** | 6974 ms | **12.7x** |
| `gpt-oss-20b` | 0% | 826 ms | 1817 ms | 2.2x |
| `qwen3-next-80b-a3b` | 0% | 896 ms | **1493 ms** | **1.7x** |
| `gpt-oss-120b` | 20% (429) | 24229 ms | 32064 ms | 1.3x |

Gemma has the best median and by far the worst tail — it is the fastest of these to
first token and the least predictable, which is exactly the distinction a p50-only
benchmark hides. Qwen is slower at the median and nearly four times tighter at p99.
`gpt-oss-120b` is a reasoning model: a ~24s TTFT is it thinking, not it stalling.

**Reasoning models need care.** They stream `delta.reasoning_content` for a long time
before any `delta.content`. Time to *first token* means the first token of any kind;
counting only `content` reports a 25s reasoning TTFT as a total failure, which is what
this harness did until the driver was fixed. A 200 that streamed nothing is recorded as
`empty_stream`, never as an HTTP status, because filing it under "200" reads as nonsense.

## Commands

| | |
|---|---|
| `tail-stress doctor <scenario>` | preflight; spends nothing |
| `tail-stress run <scenario>` | run it (`--dry-run` prints the plan and exits) |
| `tail-stress analyze <run_dir>` | rebuild `summary.json` |
| `tail-stress compare <run_dir>...` | cross-run table |
| `tail-stress decay --model <m>` | measure how long a prefix cache survives idleness |
| `tail-stress ingest` | publish summaries to the dashboard |

## How long does the prefix cache actually survive?

The documented TTL is a promise about the mechanism. What a service needs is
narrower: *after my traffic goes quiet for Δ, does the next request still read
from cache?* A load test cannot answer it — a cache read refreshes the entry's
timer, so continuous traffic under the TTL keeps a five-minute entry alive
indefinitely.

`tail-stress decay` walks a grid of idle gaps, and for each one writes an entry,
goes completely quiet for Δ, then sends **exactly one** request and reads
`cache_read` on the response. One, because the first post-idle request is the
only one that can observe the cold state — if it misses it also rewrites the
entry, and everything after it hits.

```bash
# price the grid without sending anything
tail-stress decay --model claude-haiku-4-5 --provider anthropic_vertex   --region europe-west1 --dry-run

# then run it
make decay-claude
```

It is built to refuse a result it did not measure. A gap whose *write* was
rejected is void rather than a miss — and its wait is skipped, so a failed grid
costs minutes instead of hours. A curve with holes yields no knee at all, since
a miss at 300s says nothing when 120s and 240s never ran. And a hit must read
more than `--min-read-tokens` (default 256) to count: the first real run came
back with **4 cached tokens against a 7,500-token prefix** and an earlier build
reported that as a 60-second TTL.

```
result
  probes     1 usable, 0 failed, of 1
  knee       no measurement — 1 probe(s) read fewer than 256 cached tokens,
             which is noise rather than a prefix read
```

That is the intended output for a run that measured nothing, and it is reported
separately from "no gap hit" — a miss means the entry expired, a sub-floor read
means it was never legible.

## Scenarios

One YAML per experiment in `scenarios/`, deliberately *not* a passthrough of GuideLLM
flags — it is a reviewable artifact that `flags.py` compiles down. Unknown keys are a
hard error: a typo in a research config that silently defaults is data corruption with a
plausible-looking chart attached. Secrets are never values here; `auth` names a
*provider* and the token is minted at run time.

Shipped: `mock-local` (dev), `gemma4-maas` (the subject), `vllm-local` (config only —
it has not been run against a real GPU yet).

## The one-hour token problem

GuideLLM reads `api_key` once at process start and cannot rotate it
([guidellm#1104](https://github.com/vllm-project/guidellm/issues/1104)); a GCP access
token lasts about an hour. Three responses, all implemented:

1. The token is minted immediately before `Popen`, never at config-load time.
2. `duration.check_token_budget` projects the run and **refuses to start** one that
   cannot finish, naming the fixes rather than failing at level 7 of 10.
3. `load.split: always` gives each level its own process and its own fresh token, so run
   length stops being bounded by credential lifetime. `gemma4-maas` ships with this.

A credential-injecting local proxy would remove the ceiling entirely, but it adds a
network hop whose own latency contaminates TTFT — the metric under study. Out of scope
on purpose.

## Secrets

An `api_key` in `argv` is world-readable through `/proc/*/cmdline`. The resolved spec —
token included — is written to a `0600` file created with `O_EXCL` inside a `0700`
directory, passed as `guidellm run -c <path>`, and unlinked in a `finally`. Verified: a
sentinel token appeared in **0 of 81 sampled process cmdlines** during a real run. Only
the redacted copy persists, and `provenance.json` records which mode was used.

`guidellm env` exposes no variable for a backend api key, so the env tier is unavailable;
the ladder is scenario-file, then argv with a loud warning.

## Results layout

```
results/<run_id>/
  scenario.resolved.json   # secrets redacted
  provenance.json          # versions, git sha, host, GPU, auth, estimate
  summary.json             # the normalized contract (below)
  status.json
  guidellm/                # GuideLLM's own json + html, kept for drill-down
  logs/
```

## `summary.json` — the contract

`tail_stress.summary/1`. The dashboard reads **only** this; `reader.py` is the sole
module that knows GuideLLM's field names, so an upgrade is a one-file fix instead of a
silent change in what a published chart means. Three rules it enforces:

- every latency is **milliseconds**, every rate **req/s**
- a missing value is **null**, never `0.0`
- every metric carries every percentile key, present or null

`derived` holds the quotable numbers — `max_rate_meeting_slo`, `knee`,
`tail_amplification`, `max_goodput`, `saturation` — each with the `method` string that
produced it, because they are stated conventions, not physical constants. When every
level stays inside the threshold, `knee` is `null` and says so rather than reporting the
top rate as if a knee had been found.

## Metric definitions and caveats

A number is only quotable if its definition is. These ship in `summary.notes` and render
beside the charts.

- **SLO attainment and goodput are computed here, not by GuideLLM.** 0.7.3 has no SLO
  support at all — the upstream `service_level_objectives` guide documents an unreleased
  main-branch feature, and the released package rejects `metrics.generative.slo`. So
  `tail_stress` derives them from the retained per-request records and states the rule:
  a request conforms if it succeeded and met every objective; **errored requests count
  against attainment**; **incomplete requests are excluded**, since those were cut off by
  our own `max_duration` rather than by the server.
- **`tpot_ms` includes the first-token wait**, following GuideLLM's formula, which
  differs from the common industry definition
  ([#1144](https://github.com/vllm-project/guidellm/issues/1144)).
- **`itl_ms` is a per-request average, not a per-interval distribution**
  ([#1145](https://github.com/vllm-project/guidellm/issues/1145)), so its percentiles are
  percentiles *of request means* and understate true inter-token jitter. Do not compare
  it to another tool's ITL without restating the definition.
- **Warmup metrics do not exclude occluded events**
  ([#1078](https://github.com/vllm-project/guidellm/issues/1078)); treat the lowest-load
  level with corresponding caution.
- **`request_latency` is the one unit trap** — GuideLLM reports it in seconds while every
  neighbouring latency is milliseconds. `reader.py` scales it, and a test pins that.

## Dashboard

Vite 5 + React 18 + Recharts. The recorded-runs view is fully static and needs no
backend. Pinned to Vite 5 so it still builds on Node 18 (Vite 7 needs 20.19+).

What it adds over GuideLLM's own `benchmarks.html` (which is kept and linked): several
runs and targets on shared axes, a versioned schema so an upgrade cannot invalidate old
runs, p99/p999 and SLO capacity as first-class rather than buried in a stats table, and
provenance and caveats rendered next to the numbers.

The percentile bands use one hue stepped light-to-dark — percentile depth is a magnitude,
not four unrelated categories. Attainment and error rate deliberately share one
percentage axis, because the whole question is which of them moved. Palettes were checked
with a validator, not by eye; the light-mode contrast warning is discharged by the legend,
direct labels and the table view.

## Live console

The deployed app has two tabs. **Recorded runs** renders measured GuideLLM results.
**Live console** is a control panel: set concurrency, duration and token counts, press
Go, and watch TTFT percentiles, error rate and throughput update a couple of times a
second while the load is running.

![Time to first token percentiles, live](docs/images/live-ttft.png)

![Error rate, request throughput and output tokens per second, live](docs/images/live-throughput.png)

The live console is deliberately **not** GuideLLM. It drives requests directly so it can
stream per-request outcomes and stop on demand, which a batch tool cannot do. That makes
it the right instrument for "where does this endpoint break?" and the wrong one for a
published figure — anything quotable should come from `tail-stress run`. The UI says so
next to the controls.

Two things fall out of running it server-side. Credentials come from the Cloud Run
service account via the metadata server, which refreshes on its own — so the one-hour
ceiling the CLI works around simply does not exist here; a token is fetched per request.
And the load caps (concurrency, duration, output tokens) are enforced in the API, not the
form, so a browser cannot run up an unbounded bill on a metered endpoint.

Run it locally with `make app` (see the Quickstart). `make serve` does the same with
hot reload and your active gcloud project as the default. For Google targets, run
`gcloud auth application-default login` first.

## Stored credentials

Third-party keys can live in GCP Secret Manager instead of being pasted per run,
which is what unattended runs will need. A run then names the secret rather than
carrying a key, so nothing long-lived travels through a request body.

```bash
make secrets-put   NAME=cloudflare-api-token VALUE=xxx
make secrets-grant NAME=cloudflare-api-token SA=<service account email>
make secrets-list                       # names only, never values
```

Three deliberate constraints:

- **Access is granted per secret, per account**, not project-wide: grant only the
  Cloud Run runtime account (and any scheduler account) with `make secrets-grant`.
- **A run may only name an allowlisted secret** (`TAIL_STRESS_ALLOWED_SECRETS`).
  Without that, anyone who could reach the endpoint could borrow every secret the
  runtime account can read, which would make the console a way to use credentials
  it was never meant to touch.
- **Values are written over stdin**, never as a command-line argument, because
  argv is world-readable through `/proc`.

Rotating a key is `make secrets-put` with the new value — nothing else changes,
since callers reference the name and always read `versions/latest`.

## Deploying

```bash
make deploy           # ingest + build + push to Cloud Run
make open-dashboard   # print the URL
```

Deployed with `--no-allow-unauthenticated`: an anonymous request gets **403**, and
viewing it needs an identity token, which `gcloud run services proxy` supplies. Access is
granted per-principal with `gcloud run services add-iam-policy-binding`, so sharing it
with a teammate does not mean publishing it.

`ingest` **redacts by default**, because ingest means publish. The GCP project id, the
hostname, the operator account and absolute home paths are stripped; every measurement is
kept, so a redacted dashboard is visually identical to the private one. Use
`--no-redact` when the audience is you and reproducibility matters more.

## Testing

```bash
make test
```

Roughly 290 Python tests and 50 dashboard tests. The Python suite runs **without guidellm
installed** — the analyzer's default path is plain `json` — and one test cross-checks it
against GuideLLM's own `GenerativeBenchmarksReport.load_file`, which is what would catch
an upgrade changing the report shape. Fixtures come from real mock-server runs via
`scripts/make_fixture.py`, trimmed to the fields `reader.py` declares, which doubles as a
standing assertion that nothing downstream depends on a field never named.

## Limitations

- Single-turn synthetic text only; multi-turn concurrency is incomplete upstream (#1082).
- `vllm-local.yaml` is untested — no usable GPU driver on the authoring machine.
- The MaaS cost model is a token count, not a currency figure; `summary.levels[].tokens`
  records the totals so spend is computable against current pricing.

## License

[MIT](LICENSE)
