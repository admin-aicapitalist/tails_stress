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
DEFAULT_BASE_URL = (
    f"https://aiplatform.googleapis.com/v1beta1/projects/{PROJECT_ID}"
    "/locations/global/endpoints/openapi"
)

app = FastAPI(title="tail_stress", version=__version__)

_tokens = GoogleTokenProvider() if PROJECT_ID else NoAuthProvider()
_runs: dict[str, dict[str, Any]] = {}


class StartRequest(BaseModel):
    concurrency: int = Field(4, ge=1, le=MAX_CONCURRENCY)
    duration_s: int = Field(30, ge=1, le=MAX_DURATION_S)
    prompt_tokens: int = Field(256, ge=1, le=8192)
    output_tokens: int = Field(128, ge=1, le=MAX_OUTPUT_TOKENS)
    model: str = "google/gemma-4-26b-a4b-it-maas"
    base_url: str | None = None
    request_format: str = "/chat/completions"


@app.get("/api/config")
async def config() -> dict[str, Any]:
    return {
        "version": __version__,
        "project_configured": bool(PROJECT_ID),
        "default_base_url": DEFAULT_BASE_URL if PROJECT_ID else "",
        # Verified reachable from the global endpoint on this project. Others
        # (llama, mistral, deepseek, jamba) return 404 — availability is
        # per-project, so this list is a starting point, not a guarantee.
        "models": [
            "google/gemma-4-26b-a4b-it-maas",
            "qwen/qwen3-next-80b-a3b-instruct-maas",
            "openai/gpt-oss-20b-maas",
            "openai/gpt-oss-120b-maas",
        ],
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
    base_url = req.base_url or DEFAULT_BASE_URL
    if not base_url:
        raise HTTPException(400, "no base_url configured; set GCP_PROJECT_ID or pass base_url")
    try:
        params = RunParams(
            base_url=base_url, model=req.model, concurrency=req.concurrency,
            duration_s=req.duration_s, prompt_tokens=req.prompt_tokens,
            output_tokens=req.output_tokens, request_format=req.request_format,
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
