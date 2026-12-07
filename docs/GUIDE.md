# Usage guide

Everything beyond the [README](../README.md) quickstart: the batch CLI, scenarios, the
data contract, the dashboard and live console internals, deployment and testing. For
the architecture and measurement methodology see [SPEC.md](SPEC.md); for measured
results see [FINDINGS.md](FINDINGS.md).

## Commands

| | |
|---|---|
| `tail-stress doctor <scenario>` | preflight; spends nothing |
| `tail-stress run <scenario>` | run it (`--dry-run` prints the plan and exits) |
| `tail-stress analyze <run_dir>` | rebuild `summary.json` |
| `tail-stress compare <run_dir>...` | cross-run table |
| `tail-stress decay --model <m>` | measure how long a prefix cache survives idleness |
| `tail-stress ingest` | publish summaries to the dashboard |

## Benchmarking Gemma 4 on Vertex MaaS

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

What these runs showed is written up in [FINDINGS.md](FINDINGS.md).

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

Run it locally with `make app` (see the [README quickstart](../README.md#quickstart-no-gpu-no-cloud-no-cost)). `make serve` does the same with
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
