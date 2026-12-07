# Findings

Measurements made with tail_stress against hosted endpoints. They are a snapshot:
shared-capacity endpoints change from day to day, so rerun before relying on a number.
How each figure is defined is in the [usage guide](GUIDE.md#metric-definitions-and-caveats)
and the [specification](SPEC.md).

## Gemma 4 on Vertex MaaS: not a latency story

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
