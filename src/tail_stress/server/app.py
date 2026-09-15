"""FastAPI app: serves the dashboard and drives live runs.

Access control is IAP's job — this sits behind it, so every request has already
been authenticated and authorised by Google before it arrives. The app reads
IAP's forwarded identity header only to show who is driving, never to decide
whether they may.
"""

import asyncio
import json
import os
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from tail_stress import __version__
from tail_stress.server.auth import GoogleTokenProvider, NoAuthProvider
from tail_stress.server.driver import (
    MAX_CONCURRENCY,
    MAX_DURATION_S,
    MAX_OUTPUT_TOKENS,
    DriverError,
    RunParams,
    run_live,
)

STATIC_DIR = Path(os.environ.get("TAIL_STRESS_STATIC", "/app/static"))
PROJECT_ID = os.environ.get("GCP_PROJECT_ID", "")

# Regions worth offering. `global` is its own case: the host has no region
# prefix, and several MaaS models are served *only* there — a regional URL for
# them returns FAILED_PRECONDITION rather than anything helpful.
REGIONS = [
    "global", "us-central1", "us-east1", "us-east4", "us-west1",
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
    {"id": "google/gemma-4-26b-a4b-it-maas", "regions": ["global"], "note": "MaaS · shared pool, expect 429s"},
    {"id": "qwen/qwen3-next-80b-a3b-instruct-maas", "regions": ["global"], "note": "MaaS · tightest tail observed"},
    {"id": "openai/gpt-oss-20b-maas", "regions": ["global"], "note": "MaaS · reasoning model"},
    {"id": "openai/gpt-oss-120b-maas", "regions": ["global"], "note": "MaaS · reasoning, ~25s TTFT"},
    {"id": "google/gemini-3.8-flash", "regions": ["global"], "note": "first-party · newest workhorse"},
    {"id": "google/gemini-3.7-flash", "regions": ["global"], "note": "first-party"},
    {"id": "google/gemini-3.6-flash", "regions": ["global"], "note": "first-party"},
    {"id": "google/gemini-3.1-pro-preview", "regions": ["global"], "note": "first-party · pro tier, preview"},
    {"id": "google/gemini-3-flash-preview", "regions": ["global"], "note": "first-party · preview"},
]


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

_tokens = GoogleTokenProvider() if PROJECT_ID else NoAuthProvider()
_runs: dict[str, dict[str, Any]] = {}


class StartRequest(BaseModel):
    concurrency: int = Field(4, ge=1, le=MAX_CONCURRENCY)
    duration_s: int = Field(30, ge=1, le=MAX_DURATION_S)
    prompt_tokens: int = Field(256, ge=1, le=8192)
    output_tokens: int = Field(512, ge=1, le=MAX_OUTPUT_TOKENS)
    model: str = "google/gemma-4-26b-a4b-it-maas"
    region: str = "global"
    temperature: float = Field(0.0, ge=0.0, le=2.0)
    # An explicit base_url wins over region, so any OpenAI-compatible server —
    # a local vLLM, the mock — can be driven from the same console.
    base_url: str | None = None
    request_format: str = "/chat/completions"


@app.get("/api/config")
async def config() -> dict[str, Any]:
    return {
        "version": __version__,
        "project_configured": bool(PROJECT_ID),
        "default_base_url": DEFAULT_BASE_URL,
        "regions": REGIONS,
        "models": MODELS,
        "request_formats": ["/chat/completions", "/v1/chat/completions"],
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


@app.post("/api/runs")
async def start_run(req: StartRequest) -> dict[str, str]:
    if req.region not in REGIONS and not req.base_url:
        raise HTTPException(400, f"unknown region {req.region!r}; expected one of {REGIONS}")
    base_url = req.base_url or endpoint_for(req.region)
    if not base_url:
        raise HTTPException(400, "no endpoint: set GCP_PROJECT_ID on the server or pass base_url")
    try:
        params = RunParams(
            base_url=base_url, model=req.model, concurrency=req.concurrency,
            duration_s=req.duration_s, prompt_tokens=req.prompt_tokens,
            output_tokens=req.output_tokens, request_format=req.request_format,
            temperature=req.temperature,
        ).validate()
    except DriverError as exc:
        raise HTTPException(400, str(exc)) from exc

    run_id = uuid.uuid4().hex[:12]
    _runs[run_id] = {"params": params, "stop": asyncio.Event(), "consumed": False}
    return {"run_id": run_id}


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

    async def stream():
        try:
            async for event in run_live(run["params"], _tokens, run["stop"]):
                yield f"data: {json.dumps(event)}\n\n"
        except Exception as exc:  # noqa: BLE001 - must reach the browser, not just the log
            yield f"data: {json.dumps({'type': 'error', 'message': str(exc)})}\n\n"
        finally:
            _runs.pop(run_id, None)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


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
