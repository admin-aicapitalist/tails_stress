"""A direct async load driver that reports every request as it completes.

Why not drive GuideLLM here: GuideLLM owns its own process, writes a report at
the end, and is built for a complete measured run. A live console needs the
opposite — per-request events the instant they land, and a stop button. So this
is a small purpose-built driver, and its numbers are explicitly exploratory.

Metric definitions match the batch path so the two views mean the same thing:
  ttft_ms  time from request start to the first content-bearing chunk
  itl_ms   mean gap between subsequent content chunks
  e2e_ms   request start to final chunk
"""

import asyncio
import json
import math
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

import httpx

# Server-side caps. A browser must not be able to run up an unbounded bill on a
# metered endpoint, so these are enforced here rather than in the UI.
MAX_CONCURRENCY = 64
MAX_DURATION_S = 300
# Raised for reasoning models: Gemini 3 and gpt-oss can spend hundreds of
# tokens thinking before emitting any content, and a low ceiling makes them
# untestable rather than merely cheap.
MAX_OUTPUT_TOKENS = 4096


class DriverError(RuntimeError):
    pass


@dataclass(frozen=True)
class RunParams:
    base_url: str
    model: str
    concurrency: int = 4
    duration_s: int = 30
    prompt_tokens: int = 256
    # 512, not 128. Measured on gemini-3.7-flash: a 64-token budget returned
    # no content 28.6% of the time because thinking consumed all of it, while
    # 512 returned content every time. A default that silently breaks reasoning
    # models is a worse trade than a default that bills a few more tokens.
    output_tokens: int = 512
    request_format: str = "/chat/completions"
    temperature: float = 0.0

    def validate(self) -> "RunParams":
        if not 1 <= self.concurrency <= MAX_CONCURRENCY:
            raise DriverError(f"concurrency must be 1..{MAX_CONCURRENCY}")
        if not 1 <= self.duration_s <= MAX_DURATION_S:
            raise DriverError(f"duration must be 1..{MAX_DURATION_S}s")
        if not 1 <= self.output_tokens <= MAX_OUTPUT_TOKENS:
            raise DriverError(f"output_tokens must be 1..{MAX_OUTPUT_TOKENS}")
        if not 1 <= self.prompt_tokens <= 8192:
            raise DriverError("prompt_tokens must be 1..8192")
        return self


@dataclass
class Record:
    ok: bool
    status: int | None
    ttft_ms: float | None
    itl_ms: float | None
    e2e_ms: float
    output_tokens: int
    prompt_tokens: int
    error: str | None = None
    started_at: float = 0.0
    reasoning_tokens: int = 0


def percentile(values: list[float], pct: float) -> float | None:
    """Nearest-rank, no interpolation — same convention as the batch analyzer."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]


# A prompt of roughly the requested token count. Repetition is fine: this drives
# load, and a fixed body keeps prompt length stable across requests so latency
# differences come from the server rather than from input size drift.
PUBLIC_PARAM_FIELDS = (
    "model", "base_url", "request_format", "concurrency",
    "duration_s", "prompt_tokens", "output_tokens", "temperature",
)


def public_params(params: "RunParams") -> dict[str, Any]:
    """The subset of a run's parameters that is safe to broadcast."""
    return {name: getattr(params, name, None) for name in PUBLIC_PARAM_FIELDS}


def make_prompt(tokens: int) -> str:
    word = "benchmark "
    return ("Summarize the following text.\n\n" + word * max(1, int(tokens * 0.75)))[: tokens * 6]


@dataclass
class Aggregate:
    """Rolling view pushed to the browser a few times a second."""

    started: float
    records: list[Record] = field(default_factory=list)

    def add(self, record: Record) -> None:
        self.records.append(record)

    def snapshot(self, window_s: float = 10.0) -> dict[str, Any]:
        now = time.time()
        elapsed = max(now - self.started, 1e-9)
        total = len(self.records)
        ok = [r for r in self.records if r.ok]
        errored = total - len(ok)

        recent = [r for r in self.records if now - r.started_at <= window_s]
        recent_ok = [r for r in recent if r.ok]
        window = min(elapsed, window_s)

        ttfts = [r.ttft_ms for r in ok if r.ttft_ms is not None]
        e2es = [r.e2e_ms for r in ok]
        itls = [r.itl_ms for r in ok if r.itl_ms is not None]

        by_status: dict[str, int] = {}
        for r in self.records:
            if r.ok:
                continue
            key = r.error if (r.error and r.status == 200) else str(r.status or r.error or "error")
            by_status[key] = by_status.get(key, 0) + 1

        return {
            "elapsed_s": round(elapsed, 2),
            "total": total,
            "ok": len(ok),
            "errored": errored,
            "error_rate": (errored / total) if total else 0.0,
            "rps": round(len(recent) / window, 3) if window else 0.0,
            "goodput_rps": round(len(recent_ok) / window, 3) if window else 0.0,
            # Tokens/s is the throughput number worth comparing across models:
            # req/s conflates speed with how long the answers happen to be, so
            # a terse model looks faster than a verbose one at equal capacity.
            # Output tokens/s is generation throughput; the total adds prompt
            # tokens, which is what the endpoint actually processed.
            "output_tokens_per_s": round(sum(r.output_tokens for r in recent_ok) / window, 2) if window else 0.0,
            "total_tokens_per_s": round(
                sum(r.output_tokens + r.prompt_tokens for r in recent_ok) / window, 2
            ) if window else 0.0,
            "output_tokens_total": sum(r.output_tokens for r in ok),
            "reasoning_tokens_total": sum(r.reasoning_tokens for r in ok),
            "prompt_tokens_total": sum(r.prompt_tokens for r in ok),
            "errors_by_status": by_status,
            "ttft_ms": _pcts(ttfts),
            "e2e_ms": _pcts(e2es),
            "itl_ms": _pcts(itls),
        }


# Nearest-rank needs roughly 1/(1-p) samples before a percentile is anything
# other than the worst observation. Below these counts a "p99" is just the
# slowest request wearing a statistical label, which is precisely the kind of
# quietly-wrong number this tool exists to avoid.
MIN_SAMPLES = {"p50": 4, "p90": 20, "p95": 40, "p99": 100}


def undersampled(n: int) -> list[str]:
    """Percentiles that this many samples cannot support."""
    return [p for p, need in MIN_SAMPLES.items() if n < need]


def _pcts(values: list[float]) -> dict[str, float | None]:
    return {
        "n": len(values),
        "undersampled": undersampled(len(values)),
        "p50": percentile(values, 50),
        "p90": percentile(values, 90),
        "p95": percentile(values, 95),
        "p99": percentile(values, 99),
        "max": max(values) if values else None,
    }


async def _one_request(
    client: httpx.AsyncClient, params: RunParams, token: str | None, prompt: str
) -> Record:
    url = params.base_url.rstrip("/") + params.request_format
    body = {
        "model": params.model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": params.output_tokens,
        "temperature": params.temperature,
        "stream": True,
    }
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    start = time.perf_counter()
    started_at = time.time()
    ttft: float | None = None
    chunk_times: list[float] = []
    produced = 0
    reasoning = 0
    finish_reason: str | None = None

    try:
        async with client.stream("POST", url, json=body, headers=headers) as resp:
            if resp.status_code >= 400:
                await resp.aread()
                return Record(
                    ok=False, status=resp.status_code, ttft_ms=None, itl_ms=None,
                    e2e_ms=(time.perf_counter() - start) * 1000, output_tokens=0,
                    prompt_tokens=0, error=f"HTTP {resp.status_code}", started_at=started_at,
                )
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if not payload or payload == "[DONE]":
                    continue
                try:
                    chunk = json.loads(payload)
                except ValueError:
                    continue
                choice = (chunk.get("choices") or [{}])[0]
                if choice.get("finish_reason"):
                    finish_reason = choice["finish_reason"]
                # Gemini reports thinking only in the final usage block — unlike
                # gpt-oss, it streams no reasoning deltas at all — so this is the
                # only way to see that a budget went entirely on thought.
                details = (chunk.get("usage") or {}).get("completion_tokens_details") or {}
                if details.get("reasoning_tokens"):
                    reasoning = max(reasoning, int(details["reasoning_tokens"]))
                delta = choice.get("delta") or {}
                # Reasoning models (gpt-oss, and Gemini's thinking modes) emit
                # reasoning_content for a long while before any content. Time to
                # *first token* means the first token of any kind — counting only
                # content would report a 50s TTFT as a failure, which is exactly
                # what it did before this was fixed.
                piece = delta.get("content") or delta.get("reasoning_content")
                if not piece:
                    continue
                if delta.get("reasoning_content") and not delta.get("content"):
                    reasoning += 1
                now = time.perf_counter()
                if ttft is None:
                    ttft = (now - start) * 1000
                else:
                    chunk_times.append(now)
                produced += 1
    except (httpx.HTTPError, asyncio.TimeoutError) as exc:
        return Record(
            ok=False, status=None, ttft_ms=None, itl_ms=None,
            e2e_ms=(time.perf_counter() - start) * 1000, output_tokens=0,
            prompt_tokens=0, error=type(exc).__name__, started_at=started_at,
        )

    e2e = (time.perf_counter() - start) * 1000
    itl = None
    if len(chunk_times) >= 2:
        gaps = [(b - a) * 1000 for a, b in zip(chunk_times, chunk_times[1:])]
        itl = sum(gaps) / len(gaps)
    elif ttft is not None and produced > 1:
        itl = (e2e - ttft) / max(produced - 1, 1)

    return Record(
        ok=ttft is not None, status=200, ttft_ms=ttft, itl_ms=itl, e2e_ms=e2e,
        output_tokens=produced, prompt_tokens=params.prompt_tokens,
        # A 200 that streamed nothing is a distinct failure from an HTTP error,
        # and lumping it under "200" in the error breakdown reads as nonsense.
        # Distinguish the common cause: a reasoning model whose whole output
        # budget went on thinking produced no content, but the server did
        # nothing wrong — that is a parameter problem, and saying so is the
        # difference between "raise output_tokens" and "the endpoint is broken".
        error=(
            None if ttft is not None
            else "thinking_budget_exhausted" if (finish_reason == "length" and reasoning)
            else "empty_stream"
        ),
        started_at=started_at, reasoning_tokens=reasoning,
    )


async def run_live(
    params: RunParams,
    token_provider,
    stop: asyncio.Event,
    emit_every_s: float = 0.5,
) -> AsyncIterator[dict[str, Any]]:
    """Drive load and yield events until the duration elapses or stop is set."""
    params.validate()
    prompt = make_prompt(params.prompt_tokens)
    agg = Aggregate(started=time.time())
    deadline = time.time() + params.duration_s

    # An explicit allowlist, never params.__dict__. This event is broadcast to
    # the browser and into any log that tails the stream, so a credential added
    # to RunParams later must not be able to ride along by default.
    yield {"type": "started", "at": time.time(), "params": public_params(params)}

    async with httpx.AsyncClient(timeout=httpx.Timeout(120.0)) as client:
        async def worker() -> None:
            while time.time() < deadline and not stop.is_set():
                token = await token_provider()
                record = await _one_request(client, params, token, prompt)
                agg.add(record)

        workers = [asyncio.create_task(worker()) for _ in range(params.concurrency)]
        try:
            while True:
                done = all(w.done() for w in workers)
                yield {"type": "tick", "at": time.time(), "stats": agg.snapshot()}
                if done or (time.time() >= deadline and not any(not w.done() for w in workers)):
                    break
                if stop.is_set() and done:
                    break
                await asyncio.sleep(emit_every_s)
        finally:
            for w in workers:
                w.cancel()
            await asyncio.gather(*workers, return_exceptions=True)

    yield {"type": "finished", "at": time.time(), "stats": agg.snapshot(window_s=1e9)}
