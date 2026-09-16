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

import itertools
import random

import httpx

from tail_stress.server import wire
from tail_stress.server.corpus import PromptSpec, build as build_prompt
from tail_stress.server.decay import DEFAULT_GAPS_S, estimate_duration_s, run_decay
from tail_stress.server.workload import Phase, choose_prefix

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
    # Which wire format to speak. Not cosmetic: Anthropic needs an explicit
    # cache_control block and returns event-typed SSE that an OpenAI parser
    # reads as zero tokens.
    wire_format: str = "openai"
    vertex_auth: bool = False
    # Cache controls. `cache_off` is the control arm for a cache-lift experiment.
    cache_off: bool = False
    cache_ttl: str = "5m"
    # When a family is set the corpus determines prompt size and shape, and
    # prompt_tokens is ignored — it survives only for the legacy flat-prompt
    # path. Two sources of truth for prompt size would be a quiet trap.
    family: str = "route"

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
    cache_read: int = 0
    cache_write: int = 0
    input_tokens: int = 0
    prefix_id: str = ""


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
            # Cache telemetry. Reported as null rather than 0.0 when the provider
            # sends no usage at all: absence of data is not a 0% hit rate, and
            # averaging it as one would understate caching. An intended hit rate
            # that disagrees with this is an invalidator, not a curiosity.
            "cache": _cache_stats(ok),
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


def _cache_stats(records: list["Record"]) -> dict[str, Any]:
    read = sum(r.cache_read for r in records)
    write = sum(r.cache_write for r in records)
    plain = sum(r.input_tokens for r in records)
    total = read + write + plain
    return {
        "read_tokens": read,
        "write_tokens": write,
        "uncached_input_tokens": plain,
        # None, not 0.0 — see the note at the call site.
        "observed_hit_rate": (read / total) if total else None,
        "reported": total > 0,
        "distinct_prefixes": len({r.prefix_id for r in records if r.prefix_id}),
    }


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
    client: httpx.AsyncClient, params: RunParams, token: str | None,
    spec: PromptSpec, prefix_id: str = "",
) -> Record:
    url = params.base_url.rstrip("/") + params.request_format
    fmt = "anthropic" if params.wire_format == "anthropic" else "openai"
    if fmt == "anthropic" and params.vertex_auth:
        # On Vertex the model is in the URL path and the body carries an API
        # version instead; sending `model` here is rejected.
        body = wire.vertex_anthropic_body(
            params.model, spec.cacheable_prefix, spec.varying_tail,
            params.output_tokens, params.temperature,
            cache=not params.cache_off, ttl=params.cache_ttl,
        )
    else:
        body = wire.build_body(
            fmt, model=params.model, prefix=spec.cacheable_prefix, tail=spec.varying_tail,
            max_tokens=params.output_tokens, temperature=params.temperature,
            **({"cache": not params.cache_off, "ttl": params.cache_ttl} if fmt == "anthropic" else {}),
        )
    headers = wire.auth_headers(fmt, token, vertex=params.vertex_auth)

    start = time.perf_counter()
    started_at = time.time()
    ttft: float | None = None
    chunk_times: list[float] = []
    produced = 0
    reasoning = 0
    finish_reason: str | None = None
    usage = wire.Usage()

    try:
        async with client.stream("POST", url, json=body, headers=headers) as resp:
            if resp.status_code >= 400:
                await resp.aread()
                return Record(
                    ok=False, status=resp.status_code, ttft_ms=None, itl_ms=None,
                    e2e_ms=(time.perf_counter() - start) * 1000, output_tokens=0,
                    prompt_tokens=0, error=f"HTTP {resp.status_code}", started_at=started_at,
                )
            event: str | None = None
            async for line in resp.aiter_lines():
                # Anthropic frames are event-typed; the event name decides what
                # the following data line means, so it has to be carried across.
                if line.startswith("event:"):
                    event = line[6:].strip()
                    continue
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if not payload:
                    continue

                info = wire.parse_chunk(fmt, payload, event)
                if info.finish_reason:
                    finish_reason = info.finish_reason
                if info.usage:
                    usage.merge(info.usage)
                    # Gemini reports thinking only in the final usage block; it
                    # streams no reasoning deltas at all, so this is the only
                    # place a budget spent entirely on thought becomes visible.
                    if info.usage.get("reasoning_tokens"):
                        reasoning = max(reasoning, int(info.usage["reasoning_tokens"]))
                if info.done:
                    break
                if not info.text:
                    continue
                if info.is_reasoning:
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
            else f"stream_{finish_reason}" if (finish_reason or "").startswith("error:")
            else "empty_stream"
        ),
        started_at=started_at, reasoning_tokens=reasoning,
        cache_read=usage.cache_read, cache_write=usage.cache_write,
        input_tokens=usage.input_tokens, prefix_id=prefix_id,
    )


async def run_live(
    params: RunParams,
    token_provider,
    stop: asyncio.Event,
    emit_every_s: float = 0.5,
    rho: float = 1.0,
    k: int = 1,
) -> AsyncIterator[dict[str, Any]]:
    """Drive load and yield events until the duration elapses or stop is set."""
    params.validate()
    # rho=1,k=1 reproduces the previous behaviour exactly: one prefix, reused by
    # every request.
    _phase = Phase("steady", max(params.duration_s, 1), rate=max(params.concurrency, 1),
                   rho=rho, k=k)
    _rng = random.Random(42)
    _counter = itertools.count()
    # Prompts are built per prefix id so that requests sharing an id share
    # byte-identical cacheable bytes — which is what makes reuse measurable
    # rather than accidental. Cached here so a hot prefix is not rebuilt per
    # request (rebuilding is deterministic but wasteful at high rates).
    prompts: dict[str, PromptSpec] = {}

    def prompt_for(prefix_id: str, tail_seed: str) -> PromptSpec:
        if prefix_id not in prompts:
            prompts[prefix_id] = build_prompt(params.family, prefix_id, tail_seed)
        base = prompts[prefix_id]
        # Same prefix, fresh tail: a real user turn always differs.
        return PromptSpec(id=base.id, family=base.family, segments=[
            *(seg for seg in base.segments if seg.cacheable),
            *(seg for seg in build_prompt(params.family, prefix_id, tail_seed).segments
              if not seg.cacheable),
        ])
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
                prefix_id = choose_prefix(_phase, _rng, next(_counter))
                spec = prompt_for(prefix_id, f"{prefix_id}-{time.time_ns()}")
                record = await _one_request(client, params, token, spec, prefix_id)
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


# --- The cache-decay probe, driven live -------------------------------------
#
# decay.py deliberately knows nothing about the network — its sender is
# injected so the grid can be walked instantly in tests. This is the half that
# does know: it binds that sender to a real endpoint and owns the client.

# A decay grid is mostly sleep, so it outlives the load-driver ceiling by a wide
# margin. Capped anyway: an unbounded grid on a metered endpoint is a bill.
MAX_DECAY_DURATION_S = 6 * 3600

# Below this, a "hit" is a coincidental match on something small rather than the
# prefix being read. Measured against a ~7,500-token retrieval prefix, where a
# real read returns thousands of tokens and the noise floor returned four.
DEFAULT_MIN_READ_TOKENS = 256


def probe_from_record(rec: Record) -> dict[str, Any]:
    """Read one request's outcome as a cache observation.

    The distinction that matters is between *missed* and *unknowable*. A
    provider that reports no usage at all cannot tell us whether the entry
    survived, and calling that a miss would manufacture an expiry out of
    silence — so it maps to None, not False.
    """
    if not rec.ok:
        return {"hit": None, "cache_read": 0, "cache_write": 0, "input_tokens": 0,
                "ttft_ms": None, "ok": False,
                "error": rec.error or (f"HTTP {rec.status}" if rec.status else "failed")}
    reported = rec.cache_read or rec.cache_write or rec.input_tokens
    return {
        "hit": (rec.cache_read > 0) if reported else None,
        "cache_read": rec.cache_read, "cache_write": rec.cache_write,
        "input_tokens": rec.input_tokens, "ttft_ms": rec.ttft_ms, "ok": True, "error": None,
    }


def decay_sender(client: httpx.AsyncClient, params: RunParams, token_provider):
    """Bind decay's injected `send_one` to a live endpoint.

    The prefix id keys the cacheable segments, so the warm request and the
    probe after it send byte-identical cacheable bytes — which is the whole
    mechanism under test. The tail varies on every call, as a real turn does,
    and must never be allowed to make the prefix differ.
    """
    async def send_one(prefix_id: str, warm: bool) -> dict[str, Any]:
        token = await token_provider()
        spec = build_prompt(params.family, prefix_id, f"{prefix_id}-{time.time_ns()}")
        rec = await _one_request(client, params, token, spec, prefix_id)
        return probe_from_record(rec)

    return send_one


async def run_decay_live(
    params: RunParams,
    token_provider,
    stop: asyncio.Event,
    gaps_s: tuple[float, ...] = DEFAULT_GAPS_S,
    min_read_tokens: int = DEFAULT_MIN_READ_TOKENS,
) -> AsyncIterator[dict[str, Any]]:
    """Walk a decay grid against a live endpoint, narrating as it goes.

    Emits progress rather than aggregate ticks: this is one request every few
    minutes, not a load test, and a caller watching an hour-long grid needs to
    know which gap is in flight and why the line has gone quiet.
    """
    params.validate()
    estimated = estimate_duration_s(gaps_s)
    if estimated > MAX_DECAY_DURATION_S:
        raise DriverError(
            f"grid would take ~{estimated / 3600:.1f}h, over the "
            f"{MAX_DECAY_DURATION_S / 3600:.0f}h cap; shorten gaps_s"
        )

    events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    def on_progress(message: str) -> None:
        events.put_nowait({"type": "progress", "at": time.time(), "message": message})

    async def interruptible_sleep(seconds: float) -> None:
        """Wait out a gap, but let the stop button cut it short.

        A plain sleep would leave a caller who pressed stop watching an
        hour-long gap elapse before anything happened.
        """
        try:
            await asyncio.wait_for(stop.wait(), timeout=seconds)
        except (asyncio.TimeoutError, TimeoutError):
            return

    yield {"type": "started", "at": time.time(), "params": public_params(params),
           "gaps_s": list(gaps_s), "estimated_duration_s": estimated,
           "min_read_tokens": min_read_tokens}

    async with httpx.AsyncClient(timeout=httpx.Timeout(120.0)) as client:
        send_one = decay_sender(client, params, token_provider)

        async def guarded(prefix_id: str, warm: bool) -> dict[str, Any]:
            # Stop must not be able to strand the grid mid-sandwich: a probe
            # sent after a stop would be scored against an entry whose gap was
            # cut short, which is a wrong measurement rather than a missing one.
            if stop.is_set():
                return {"hit": None, "cache_read": 0, "cache_write": 0, "input_tokens": 0,
                        "ttft_ms": None, "ok": False, "error": "stopped"}
            return await send_one(prefix_id, warm)

        task = asyncio.create_task(run_decay(
            guarded, gaps_s=gaps_s, ttl=params.cache_ttl, model=params.model,
            sleep=interruptible_sleep, on_progress=on_progress,
        ))
        while not task.done() or not events.empty():
            try:
                yield await asyncio.wait_for(events.get(), timeout=0.5)
            except (asyncio.TimeoutError, TimeoutError):
                continue
        curve = await task

    yield {"type": "finished", "at": time.time(),
           "stopped": stop.is_set(), "curve": curve.to_dict(min_read_tokens)}
