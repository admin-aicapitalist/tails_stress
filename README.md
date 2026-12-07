# tail_stress

Tail-latency stress testing for LLM endpoints.

Most LLM latency numbers are a median, taken one request at a time, with the error rate
left out. tail_stress pushes an endpoint from idle to saturation and records where the
**tail** breaks, where SLO attainment collapses, and whether the cause was latency or
rejection. It works with Google Vertex AI (Gemma, Gemini, Qwen, gpt-oss), Claude on
Vertex, Cloudflare Workers AI, and any OpenAI-compatible server (vLLM, a mock, others).

It has two parts:

- **Live console** (web UI). Pick a provider and model, set concurrency and duration,
  press Go, and watch TTFT percentiles, error rate and throughput update while the load
  runs. Targets and credentials are configured in the UI.
- **Batch CLI** (`tail-stress run`). Reproducible sweeps driven by
  [GuideLLM](https://github.com/vllm-project/guidellm) from a YAML scenario, a normalized
  `summary.json`, and a static dashboard for comparing runs.

## Screenshots

![Live console driving Gemma 4 on Vertex: settings panel, endpoint, and live KPIs](docs/images/live-console.png)

![Time to first token percentiles, live](docs/images/live-ttft.png)

![Error rate, request throughput and output tokens per second, live](docs/images/live-throughput.png)

## Requirements

Python 3.12+ with [uv](https://docs.astral.sh/uv/), and Node 18.18+ with npm. Cloud
targets also need the matching account (Google Cloud for Vertex, Cloudflare for Workers
AI). Nothing here needs a GPU.

## Install

```bash
git clone https://github.com/admin-aicapitalist/tails_stress.git
cd tails_stress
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

### Credentials per provider

**Google Vertex and Claude on Vertex.** One-time, on the machine running the app:

```bash
gcloud auth application-default login                  # prints a URL to open in any browser
gcloud auth application-default set-quota-project <project-id>
```

Enable the model in Model Garden for that project (MaaS models must be accepted first).
Then in **settings**: GCP project id = your project, auth = *Google credentials (ADC)*.
Restart the app after logging in if it was already running.

**Cloudflare Workers AI.** Provider *Cloudflare Workers AI*, **account id** from the
Cloudflare dashboard, auth = *API key* with a Workers AI token.

**OpenAI-compatible servers.** Provider *OpenAI-compatible*, **endpoint override** = the
server's base URL, **request path** to match it (`/v1/chat/completions` for most), auth =
*API key* or *none*. The URL is resolved on the machine running the app.

**Keys kept on the server instead of the browser (optional).** Store the key in Google
Secret Manager with `make secrets-put NAME=cloudflare-api-token VALUE=<token>` and choose
auth = *Secret Manager*. Only names listed in `TAIL_STRESS_ALLOWED_SECRETS` (default
`cloudflare-api-token`) can be used.

Vertex and Cloudflare bill per token. Duration and concurrency decide the spend.


## Documentation

- [Usage guide](docs/GUIDE.md): the batch CLI, scenarios, the prefix-cache decay probe,
  the `summary.json` contract, metric caveats, deploying to Cloud Run, testing.
- [Findings](docs/FINDINGS.md): what the measurements showed on hosted endpoints.
- [Technical specification](docs/SPEC.md): architecture, methodology, security model.

## License

[MIT](LICENSE)

## Author

Andriy Batutin
