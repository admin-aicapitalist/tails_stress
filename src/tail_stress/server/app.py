"""FastAPI app: serves the dashboard and drives live runs.

Access control is IAP's job — this sits behind it, so every request has already
been authenticated and authorised by Google before it arrives. The app reads
IAP's forwarded identity header only to show who is driving, never to decide
whether they may.
"""

import asyncio
import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from tail_stress import __version__
from tail_stress.server.scrub import scrub
from tail_stress.server.secrets import SecretError, SecretTokenProvider
from tail_stress.server import scheduled as sched
from tail_stress.server.store import GcsRunStore, MemoryRunStore, build_live_record
from tail_stress.server.auth import GoogleTokenProvider, NoAuthProvider, StaticTokenProvider
from tail_stress.server.driver import (
    DEFAULT_MIN_READ_TOKENS,
    MAX_CONCURRENCY,
    MAX_DECAY_DURATION_S,
    MAX_DURATION_S,
    MAX_OUTPUT_TOKENS,
    DriverError,
    RunParams,
    run_decay_live,
    run_live,
)
from tail_stress.server.decay import DEFAULT_GAPS_S, estimate_duration_s

STATIC_DIR = Path(os.environ.get("TAIL_STRESS_STATIC", "/app/static"))
# The server-wide default. The UI can name a different project per run, so a
# local launch needs no environment at all.
PROJECT_ID = os.environ.get("GCP_PROJECT_ID", "")

# GCP's own rule for project ids. Checked because the id is spliced into a URL
# path, and a value with a slash in it would point the request somewhere else.
PROJECT_ID_RE = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")

# Which Secret Manager secrets a run may name. An allowlist rather than a free
# string: the runtime account can read several secrets, and letting a request
# choose any of them would make this endpoint a way to use credentials it was
# never meant to touch.
ALLOWED_SECRETS = {
    s.strip() for s in os.environ.get(
        "TAIL_STRESS_ALLOWED_SECRETS", "cloudflare-api-token"
    ).split(",") if s.strip()
}

# Regions worth offering. `global` is its own case: the host has no region
# prefix, and several MaaS models are served *only* there — a regional URL for
# them returns FAILED_PRECONDITION rather than anything helpful.
REGIONS = [
    "global", "us-central1", "us-east1", "us-east4", "us-east5", "us-west1",
    "europe-west1", "europe-west4", "asia-northeast1", "asia-southeast1",
]

# Which endpoint a model is actually reachable on, established by probing this
# project. Availability is per-project, so treat it as a starting point: the UI
# lets any model id be typed, and a wrong one surfaces as a clear 404.
#
# Gemini 3 is global-only, which inverts the Gemini 2.x rule — 2.5 was reachable
# regionally. Probing beats assuming here: `gemini-3.1-pro` 404s while
# `gemini-3.1-pro-preview` works, and the Flash line is versioned 3.6/3.7/3.8
# rather than carrying a plain `gemini-3-flash` id.
MODELS = [
    {"id": "google/gemma-4-26b-a4b-it-maas", "provider": "vertex", "regions": ["global"], "note": "MaaS · shared pool, expect 429s"},
    {"id": "qwen/qwen3-next-80b-a3b-instruct-maas", "provider": "vertex", "regions": ["global"], "note": "MaaS · tightest tail observed"},
    {"id": "openai/gpt-oss-20b-maas", "provider": "vertex", "regions": ["global"], "note": "MaaS · reasoning model"},
    {"id": "openai/gpt-oss-120b-maas", "provider": "vertex", "regions": ["global"], "note": "MaaS · reasoning, ~25s TTFT"},
    {"id": "google/gemini-3.8-flash", "provider": "vertex", "regions": ["global"], "note": "first-party · newest workhorse"},
    {"id": "google/gemini-3.7-flash", "provider": "vertex", "regions": ["global"], "note": "first-party"},
    {"id": "google/gemini-3.6-flash", "provider": "vertex", "regions": ["global"], "note": "first-party"},
    {"id": "google/gemini-3.1-pro-preview", "provider": "vertex", "regions": ["global"], "note": "first-party · pro tier, preview"},
    {"id": "google/gemini-3-flash-preview", "provider": "vertex", "regions": ["global"], "note": "first-party · preview"},
    # Cloudflare Workers AI — edge inference, needs an account id and an API
    # token. Current generation only: the catalog moves and deprecated ids fail
    # with HTTP 410, so this list is dated and worth re-probing.
    # Verified against the live catalog 2026-09-16.
    #
    # The first three deliberately mirror models also served on Vertex, which is
    # what makes a same-model, two-provider tail comparison possible.
    {"id": "@cf/google/gemma-4-26b-a4b-it", "provider": "cloudflare", "regions": [],
     "note": "also on Vertex MaaS · reasoning · direct comparison"},
    {"id": "@cf/openai/gpt-oss-120b", "provider": "cloudflare", "regions": [],
     "note": "also on Vertex MaaS · reasoning · 128k"},
    {"id": "@cf/openai/gpt-oss-20b", "provider": "cloudflare", "regions": [],
     "note": "also on Vertex MaaS · reasoning · 128k"},
    {"id": "@cf/zai-org/glm-5.3", "provider": "cloudflare", "regions": [],
     "note": "1.3M context"},
    {"id": "@cf/zai-org/glm-5.3-flash", "provider": "cloudflare", "regions": [],
     "note": "1.3M context · flash tier"},
    {"id": "@cf/deepseek-ai/deepseek-v4-pro-0813", "provider": "cloudflare", "regions": [],
     "note": "1M context · pro tier"},
    {"id": "@cf/deepseek-ai/deepseek-v4-flash-0731", "provider": "cloudflare", "regions": [],
     "note": "1.3M context · flash tier"},
    {"id": "@cf/moonshotai/kimi-k2.7-code", "provider": "cloudflare", "regions": [],
     "note": "262k context · code"},
    {"id": "@cf/qwen/qwen3.8-27b", "provider": "cloudflare", "regions": [],
     "note": "262k context"},
    {"id": "@cf/nvidia/nemotron-3-120b-a12b", "provider": "cloudflare", "regions": [],
     "note": "256k context · MoE"},
    {"id": "@cf/meta/llama-4-scout-17b-16e-instruct", "provider": "cloudflare", "regions": [],
     "note": "131k context · MoE"},
    {"id": "@cf/mistralai/mistral-small-3.1-24b-instruct", "provider": "cloudflare", "regions": [],
     "note": "128k context"},
    # Claude on Vertex. Listed in the us-central1 catalog but each model needs
    # enabling in Model Garden first — until then every call returns NOT_FOUND
    # with "your project does not have access to it", which reads like a wrong
    # model id rather than a missing entitlement.
    # Enabled in Model Garden but on zero token-per-minute quota, so every
    # request 429s. That 429 names a quota metric, unlike Gemma MaaS's
    # capacity 429 — this one is raisable by request.
    {"id": "claude-opus-5", "provider": "anthropic_vertex", "regions": ["us-central1"],
     "note": "enabled · zero token-per-minute quota, request an increase"},
    # Servable in six regions but NOT us-central1, which returns
    # FAILED_PRECONDITION rather than a 404 — enablement and servability are
    # separate facts and neither implies the other.
    {"id": "claude-haiku-4-5", "provider": "anthropic_vertex",
     "regions": ["global", "us-east5", "us-east1", "europe-west1", "europe-west4", "asia-southeast1"],
     "note": "enabled · zero quota · explicit cache_control, 4096-token minimum"},
    {"id": "claude-sonnet-5", "provider": "anthropic_vertex", "regions": ["us-central1"],
     "note": "not enabled in Model Garden"},
]


def anthropic_vertex_endpoint(region: str, model: str, project_id: str = "") -> str:
    """Full URL for a Claude model on Vertex — the model is part of the path."""
    from tail_stress.server.wire import vertex_anthropic_url

    return vertex_anthropic_url(project_id or PROJECT_ID, region, model)


def cloudflare_endpoint(account_id: str) -> str:
    """Cloudflare Workers AI's OpenAI-compatible base.

    Bearer auth and an OpenAI-shaped body, so the existing driver drives it
    unchanged — the only provider-specific part is assembling this URL.
    """
    return f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1"


def endpoint_for(region: str, project_id: str = "") -> str:
    """Vertex's OpenAI-compatible endpoint for a region.

    The base already ends in /endpoints/openapi, so the caller appends
    /chat/completions — not /v1/chat/completions, which 404s.
    """
    project_id = project_id or PROJECT_ID
    if not project_id:
        return ""
    host = "aiplatform.googleapis.com" if region == "global" else f"{region}-aiplatform.googleapis.com"
    return f"https://{host}/v1beta1/projects/{project_id}/locations/{region}/endpoints/openapi"


DEFAULT_BASE_URL = endpoint_for("global")

app = FastAPI(title="tail_stress", version=__version__)

# Always Google ADC, resolved lazily on first use: a project id may arrive with
# the request, so whether credentials are needed is not known at import time.
_tokens = GoogleTokenProvider()


def _is_google_host(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host == "googleapis.com" or host.endswith(".googleapis.com")

# Falls back to memory when no bucket is set, so local dev and the whole test
# suite work with no GCP at all.
RUNS_BUCKET = os.environ.get("RUNS_BUCKET", "")
_store = GcsRunStore(RUNS_BUCKET, _tokens) if RUNS_BUCKET else MemoryRunStore()
_runs: dict[str, dict[str, Any]] = {}

# A run is created by POST and only cleaned up when its event stream closes. A
# caller that starts a run and never connects would otherwise leave its
# credential resident indefinitely, so unconsumed runs are swept on the next
# POST. No background task, no new failure mode.
UNCONSUMED_TTL_S = 120
MAX_PENDING_RUNS = 32


def _reap(now: float | None = None) -> int:
    now = time.monotonic() if now is None else now
    stale = [
        rid for rid, run in _runs.items()
        if not run["consumed"] and now - run["created"] > UNCONSUMED_TTL_S
    ]
    for rid in stale:
        _runs.pop(rid, None)
    return len(stale)


class StartRequest(BaseModel):
    concurrency: int = Field(4, ge=1, le=MAX_CONCURRENCY)
    duration_s: int = Field(30, ge=1, le=MAX_DURATION_S)
    prompt_tokens: int = Field(256, ge=1, le=8192)
    output_tokens: int = Field(512, ge=1, le=MAX_OUTPUT_TOKENS)
    model: str = "google/gemma-4-26b-a4b-it-maas"
    region: str = "global"
    temperature: float = Field(0.0, ge=0.0, le=2.0)
    # How to authenticate to the target:
    #   adc    — the Cloud Run service account (Google endpoints only)
    #   bearer — a key the caller supplies below, used for this run and dropped
    #   none   — unauthenticated target (the mock, a local vLLM)
    #   secret — read the key from Secret Manager by name (unattended runs)
    auth_mode: Literal["adc", "bearer", "none", "secret"] = "adc"
    # auth_mode='secret' only: the Secret Manager secret holding the key.
    secret_name: str | None = None
    # Never stored, never logged, never echoed. Lifted out of the request in
    # start_run and held beside the params rather than inside them, because the
    # params are broadcast over SSE.
    api_key: str | None = Field(default=None, repr=False)
    # An explicit base_url wins over region, so any OpenAI-compatible server —
    # a local vLLM, the mock — can be driven from the same console.
    base_url: str | None = None
    request_format: str = "/chat/completions"
    provider: Literal["vertex", "cloudflare", "openai_compatible", "anthropic_vertex"] = "vertex"
    # Cloudflare only: the account whose Workers AI endpoint to drive.
    account_id: str | None = None
    # Overrides the server's GCP_PROJECT_ID for this run. Set from the UI's
    # settings panel; validated before it touches a URL.
    project_id: str | None = None


@app.get("/api/config")
async def config() -> dict[str, Any]:
    return {
        "version": __version__,
        "project_configured": bool(PROJECT_ID),
        "default_base_url": DEFAULT_BASE_URL,
        "regions": REGIONS,
        "models": MODELS,
        "providers": ["vertex", "cloudflare", "openai_compatible", "anthropic_vertex"],
        "request_formats": ["/chat/completions", "/v1/chat/completions"],
        "allowed_secrets": sorted(ALLOWED_SECRETS),
        "limits": {
            "max_concurrency": MAX_CONCURRENCY,
            "max_duration_s": MAX_DURATION_S,
            "max_output_tokens": MAX_OUTPUT_TOKENS,
        },
        "auth": await _tokens.describe(),
    }


@app.get("/api/whoami")
async def whoami(request: Request) -> dict[str, Any]:
    # Set by IAP once it has authenticated the caller. Display only.
    email = request.headers.get("x-goog-authenticated-user-email", "")
    return {"email": email.split(":")[-1] if email else None}


def _prepare(req: StartRequest, **param_overrides: Any) -> tuple[RunParams, Any]:
    """Resolve a request into driver params and a token provider.

    Shared by the load driver and the decay probe: both target the same
    endpoints with the same credentials, and letting them drift apart would
    mean a provider that works for one silently misbehaves for the other.
    """
    project_id = (req.project_id or "").strip() or PROJECT_ID
    if req.project_id and not PROJECT_ID_RE.match(project_id):
        raise HTTPException(400, f"invalid GCP project id {project_id!r}")
    base_url = req.base_url
    if not base_url:
        if req.provider == "anthropic_vertex":
            if req.region not in REGIONS:
                raise HTTPException(400, f"unknown region {req.region!r}")
            if not project_id:
                raise HTTPException(400, "anthropic_vertex needs a GCP project id (set it in Settings)")
            # The model is in the path, so the whole URL is the base and the
            # request_format suffix must be empty.
            base_url = anthropic_vertex_endpoint(req.region, req.model, project_id)
            # The verb is already in base_url, so nothing may be appended.
            req = req.model_copy(update={"request_format": ""})
        elif req.provider == "cloudflare":
            if not req.account_id:
                raise HTTPException(400, "Cloudflare Workers AI needs an account_id")
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", req.account_id):
                # Spliced into the URL path, like the project id.
                raise HTTPException(400, "invalid Cloudflare account_id")
            base_url = cloudflare_endpoint(req.account_id)
        elif req.provider == "openai_compatible":
            raise HTTPException(400, "provider 'openai_compatible' requires an explicit base_url")
        else:
            if req.region not in REGIONS:
                raise HTTPException(400, f"unknown region {req.region!r}; expected one of {REGIONS}")
            base_url = endpoint_for(req.region, project_id)
    if not base_url:
        raise HTTPException(400, "no endpoint: set a GCP project id in Settings, or an endpoint override")
    try:
        params = RunParams(
            base_url=base_url, model=req.model, concurrency=req.concurrency,
            duration_s=req.duration_s, prompt_tokens=req.prompt_tokens,
            output_tokens=req.output_tokens, request_format=req.request_format,
            temperature=req.temperature,
            # Claude speaks its own wire format; on Vertex it authenticates with
            # a Google bearer rather than x-api-key.
            wire_format="anthropic" if req.provider == "anthropic_vertex" else "openai",
            vertex_auth=req.provider == "anthropic_vertex",
            **param_overrides,
        ).validate()
    except DriverError as exc:
        raise HTTPException(400, str(exc)) from exc

    if req.auth_mode == "bearer" and not req.api_key:
        raise HTTPException(400, "auth_mode 'bearer' requires an api_key")
    if req.auth_mode == "secret":
        if not req.secret_name:
            raise HTTPException(400, "auth_mode 'secret' requires a secret_name")
        if not project_id:
            raise HTTPException(400, "auth_mode 'secret' needs a GCP project id (set it in Settings)")
        if req.secret_name not in ALLOWED_SECRETS:
            # An allowlist, not an arbitrary name: otherwise any caller who can
            # reach this endpoint could read every secret the runtime account
            # has access to, turning the console into a secret-exfiltration tool.
            raise HTTPException(403, f"secret {req.secret_name!r} is not allowed for runs")

    provider = (
        StaticTokenProvider(req.api_key) if req.auth_mode == "bearer" and req.api_key
        else SecretTokenProvider(project_id, req.secret_name, _tokens) if req.auth_mode == "secret"
        else NoAuthProvider() if req.auth_mode == "none"
        # A Google access token is only ever sent to Google. Anything else in
        # 'adc' mode goes unauthenticated, which is what the mock and a local
        # vLLM want, and a clear 401 for anything that does need a key.
        else _tokens if _is_google_host(base_url)
        else NoAuthProvider()
    )
    return params, provider


def _register(req: StartRequest, params: RunParams, provider: Any, **extra: Any) -> str:
    _reap()
    if len(_runs) >= MAX_PENDING_RUNS:
        raise HTTPException(429, "too many runs in flight; retry shortly")

    run_id = uuid.uuid4().hex[:12]
    _runs[run_id] = {
        "created": time.monotonic(),
        "params": params,
        "provider": provider,
        "secrets": {req.api_key} if req.api_key else set(),
        "stop": asyncio.Event(),
        "consumed": False,
        "mode": "load",
        **extra,
    }
    return run_id


@app.post("/api/runs")
async def start_run(req: StartRequest) -> dict[str, str]:
    params, provider = _prepare(req)
    return {"run_id": _register(req, params, provider)}


class DecayRequest(StartRequest):
    """A decay probe reuses every targeting field and adds the grid.

    duration_s and concurrency are inherited but unused: the probe sends one
    request per gap by construction, and a concurrent decay probe would measure
    its own warm-up.
    """
    # Which prompt shape to probe with. Defaults to the retrieval family, whose
    # large cacheable prefix is where a cache read is unambiguous — a small
    # prompt can fall under a provider's cacheable minimum and never cache at all.
    family: str = "retrieval"
    cache_ttl: str = "5m"
    gaps_s: list[float] | None = None
    min_read_tokens: int = Field(DEFAULT_MIN_READ_TOKENS, ge=0)


@app.post("/api/decay")
async def start_decay(req: DecayRequest) -> dict[str, Any]:
    # `is None` rather than falsy: an explicit empty grid is a mistake worth
    # reporting, and quietly substituting a three-hour default for it would be
    # the most expensive possible reading of "nothing".
    gaps = DEFAULT_GAPS_S if req.gaps_s is None else tuple(req.gaps_s)
    if not gaps:
        raise HTTPException(400, "gaps_s must not be empty")
    if any(g < 0 for g in gaps):
        raise HTTPException(400, "gaps_s must be non-negative")
    if list(gaps) != sorted(gaps):
        # An unsorted grid still runs, but the curve reads as noise: survival is
        # only interpretable against increasing idleness.
        raise HTTPException(400, "gaps_s must be ascending")
    estimated = estimate_duration_s(gaps)
    if estimated > MAX_DECAY_DURATION_S:
        raise HTTPException(
            400,
            f"grid would take ~{estimated / 3600:.1f}h, over the "
            f"{MAX_DECAY_DURATION_S / 3600:.0f}h cap; shorten gaps_s",
        )
    params, provider = _prepare(req, family=req.family, cache_ttl=req.cache_ttl)
    run_id = _register(
        req, params, provider,
        mode="decay", gaps_s=gaps, min_read_tokens=req.min_read_tokens,
    )
    return {"run_id": run_id, "estimated_duration_s": estimated, "gaps_s": list(gaps)}


@app.post("/api/runs/{run_id}/stop")
async def stop_run(run_id: str) -> dict[str, bool]:
    run = _runs.get(run_id)
    if run is None:
        raise HTTPException(404, "unknown run")
    run["stop"].set()
    return {"stopped": True}


@app.get("/api/runs/{run_id}/events")
async def events(run_id: str) -> StreamingResponse:
    run = _runs.get(run_id)
    if run is None:
        raise HTTPException(404, "unknown run")
    if run["consumed"]:
        raise HTTPException(409, "event stream already consumed")
    run["consumed"] = True

    secrets = run.get("secrets") or set()

    if run.get("mode") == "decay":
        source = run_decay_live(
            run["params"], run["provider"], run["stop"],
            gaps_s=run["gaps_s"], min_read_tokens=run["min_read_tokens"],
        )
    else:
        source = run_live(run["params"], run["provider"], run["stop"])

    async def stream():
        try:
            async for event in source:
                yield f"data: {json.dumps(event)}\n\n"
        except SecretError as exc:
            yield f"data: {json.dumps({'type': 'error', 'message': str(exc)})}\n\n"
        except Exception as exc:  # noqa: BLE001 - must reach the browser, not just the log
            # An exception's text can carry a URL or header containing the key,
            # so nothing reaches the browser unscrubbed.
            yield f"data: {json.dumps({'type': 'error', 'message': scrub(str(exc), secrets)})}\n\n"
        finally:
            # Drops the params, the provider and the key together.
            _runs.pop(run_id, None)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


class ScheduledRequest(BaseModel):
    schedule_id: str = Field("default", max_length=64)
    params: StartRequest


@app.post("/api/scheduled/run")
async def scheduled_run(req: ScheduledRequest, request: Request) -> dict[str, Any]:
    """Run a benchmark to completion and store the result.

    Synchronous on purpose. A scheduled run has no browser to stream to, and
    running inline means the caller's HTTP status *is* the outcome — Cloud
    Scheduler surfaces a failure rather than it vanishing into a background
    task. Duration is capped well inside Cloud Run's request timeout.
    """
    try:
        sched.verify_caller(request.headers, require=bool(sched.SCHEDULER_SA_EMAIL))
    except sched.ScheduleError as exc:
        raise HTTPException(403, str(exc)) from exc

    params = sched.clamp(req.params.model_dump(exclude={"api_key"}))
    try:
        sched.check_budget(await _store.list(limit=500), sched.projected_tokens(params))
    except sched.BudgetExceeded as exc:
        # Persisted, not just refused: a silent skip is indistinguishable from a
        # cron that never fired.
        record = build_live_record(
            run_id=f"skipped-{uuid.uuid4().hex[:8]}", params=params, stats={},
            created_utc=sched.utc_now(), schedule_id=req.schedule_id,
            label=f"{params.get('model','run')} · skipped (budget)",
        )
        record["kind"] = "skipped"
        record["notes"].append(str(exc))
        await _store.put(record)
        raise HTTPException(429, str(exc)) from exc

    # One run per schedule at a time. Slow runs must not stack up behind a cron
    # that fires faster than they finish.
    lock = f"schedule-{req.schedule_id}"
    ttl = params["duration_s"] + 180
    if not await _store.acquire(lock, ttl):
        return {"skipped": "already running", "schedule_id": req.schedule_id}

    try:
        start = StartRequest(**{**params, "api_key": req.params.api_key})
        started = await start_run(start)
        run = _runs.pop(started["run_id"], None)
        if run is None:
            raise HTTPException(500, "run vanished before it could start")

        stats: dict[str, Any] = {}
        series: list[dict[str, Any]] = []
        async for event in run_live(run["params"], run["provider"], run["stop"]):
            if event["type"] in ("tick", "finished") and event.get("stats"):
                stats = event["stats"]
                series.append({"t": stats.get("elapsed_s"), "rps": stats.get("rps"),
                               "error_rate": stats.get("error_rate"),
                               "ttft_p50": (stats.get("ttft_ms") or {}).get("p50")})

        record = build_live_record(
            run_id=started["run_id"], params=params, stats=stats, series=series,
            created_utc=sched.utc_now(), schedule_id=req.schedule_id,
        )
        await _store.put(record)
        return {"run_id": started["run_id"], "ok": True,
                "requests": stats.get("total"), "error_rate": stats.get("error_rate")}
    finally:
        await _store.release(lock)


@app.get("/api/history")
async def history(limit: int = 100) -> dict[str, Any]:
    """Stored runs, newest first. Index comes from object metadata, not a file."""
    return {"schema_version": "tail_stress.live/1", "runs": await _store.list(limit=limit)}


@app.get("/api/history/{run_id}")
async def history_run(run_id: str) -> dict[str, Any]:
    record = await _store.get(run_id)
    if record is None:
        raise HTTPException(404, "unknown run")
    return record


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


if STATIC_DIR.is_dir():
    app.mount("/assets", StaticFiles(directory=STATIC_DIR / "assets"), name="assets")
    app.mount("/runs", StaticFiles(directory=STATIC_DIR / "runs"), name="runs")

    @app.get("/{path:path}")
    async def spa(path: str):
        candidate = STATIC_DIR / path
        if path and candidate.is_file():
            return FileResponse(candidate)
        index = STATIC_DIR / "index.html"
        if index.is_file():
            return FileResponse(index)
        return JSONResponse({"error": "dashboard not built"}, status_code=404)
