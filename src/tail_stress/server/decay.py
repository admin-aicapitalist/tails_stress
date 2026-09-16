"""Measuring how long a prefix cache actually survives.

The documented TTL is a promise about the mechanism, not a measurement of it.
What a service needs to know is different and narrower: after my traffic goes
quiet for Δ, does the next request still read from cache? That question cannot
be answered by a load test, because load keeps the entry alive — a cache read
refreshes the entry's timer, so continuous traffic under the TTL keeps a
five-minute entry alive indefinitely.

So the probe is deliberately not a load test. For each gap Δ:

    write the entry  →  wait Δ with no traffic at all  →  send exactly one
    request  →  read cache_read on that response

One request, because the first post-idle request is the only one that can
observe the cold state: if it misses it also rewrites the entry, and every
request after it hits. A second sample would measure the write it just caused.

The output is a survival curve — hit or miss against Δ — and the knee in it is
the real TTL for this workload, which is the number that decides whether paying
2x for a one-hour TTL is worth it.
"""

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Callable

# Spanning the documented five-minute boundary closely, then coarsely out past
# an hour: the interesting structure is at the boundary, not in the tail.
DEFAULT_GAPS_S = (0, 30, 60, 120, 240, 300, 360, 480, 900, 1800, 2700, 3900)


@dataclass
class Probe:
    gap_s: float
    hit: bool | None            # None when the provider reported no usage
    cache_read: int
    cache_write: int
    input_tokens: int
    ttft_ms: float | None
    ok: bool
    error: str | None = None

    @property
    def hit_rate(self) -> float | None:
        total = self.cache_read + self.cache_write + self.input_tokens
        return (self.cache_read / total) if total else None


@dataclass
class DecayCurve:
    model: str
    ttl: str
    probes: list[Probe] = field(default_factory=list)

    @property
    def observable(self) -> bool:
        """Whether the provider reports cache usage at all.

        Without it the curve is not a cache measurement — TTFT alone cannot
        distinguish a cold cache from a busy server.
        """
        return any(p.hit is not None for p in self.probes)

    def survived_to(self) -> float | None:
        """The longest gap after which the next request still hit.

        Reported as the *observed* survival, not as "the TTL": an entry can be
        evicted early under memory pressure, so this is a lower bound on the
        mechanism and an upper bound on what you can rely on.
        """
        hits = [p.gap_s for p in self.probes if p.hit]
        return max(hits) if hits else None

    def first_miss_after(self) -> float | None:
        misses = [p.gap_s for p in self.probes if p.hit is False]
        return min(misses) if misses else None

    def knee(self) -> dict[str, Any]:
        survived, missed = self.survived_to(), self.first_miss_after()
        return {
            "survived_to_s": survived,
            "first_miss_at_s": missed,
            # The true expiry sits between the two; a probe grid cannot locate
            # it more precisely than the gap between adjacent points.
            "knee_between_s": [survived, missed] if survived is not None and missed else None,
            "observable": self.observable,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "model": self.model, "ttl": self.ttl, "knee": self.knee(),
            "probes": [
                {"gap_s": p.gap_s, "hit": p.hit, "cache_read": p.cache_read,
                 "cache_write": p.cache_write, "ttft_ms": p.ttft_ms,
                 "ok": p.ok, "error": p.error}
                for p in self.probes
            ],
        }


async def run_decay(
    send_one: Callable[[str, bool], Any],
    gaps_s: tuple[float, ...] = DEFAULT_GAPS_S,
    ttl: str = "5m",
    model: str = "",
    sleep: Callable[[float], Any] = asyncio.sleep,
    on_progress: Callable[[str], None] | None = None,
) -> DecayCurve:
    """Walk the gap grid.

    `send_one(prefix_id, warm)` sends exactly one request and returns a Probe-ish
    record; it is injected so this is testable without a network and reusable
    across providers.

    Each gap gets its **own prefix**. Reusing one prefix across gaps would mean
    every probe after the first measures an entry that the previous probe just
    refreshed — the measurement would describe the probe schedule rather than
    the cache.
    """
    curve = DecayCurve(model=model, ttl=ttl)
    for gap in gaps_s:
        prefix = f"decay-{int(gap)}-{int(time.time())}"
        if on_progress:
            on_progress(f"warming {prefix}")
        await send_one(prefix, True)          # establishes the entry
        if gap:
            if on_progress:
                on_progress(f"idle {gap:.0f}s")
            await sleep(gap)
        if on_progress:
            on_progress(f"probing after {gap:.0f}s")
        probe = await send_one(prefix, False)  # the one observation that counts
        curve.probes.append(Probe(
            gap_s=gap, hit=probe.get("hit"), cache_read=probe.get("cache_read", 0),
            cache_write=probe.get("cache_write", 0), input_tokens=probe.get("input_tokens", 0),
            ttft_ms=probe.get("ttft_ms"), ok=probe.get("ok", False), error=probe.get("error"),
        ))
    return curve


def estimate_duration_s(gaps_s: tuple[float, ...], per_request_s: float = 8.0) -> float:
    """Wall clock for a grid — these are slow by construction, and a grid out to
    an hour costs over two hours of mostly waiting."""
    return sum(gaps_s) + 2 * per_request_s * len(gaps_s)
