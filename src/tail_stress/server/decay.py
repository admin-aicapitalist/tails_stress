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
    # Whether the warming request that was supposed to create the entry
    # succeeded. A gap whose write never landed is not a miss — there was
    # nothing there to expire — and scoring it as one would drag the knee
    # toward zero on exactly the endpoints that reject most requests.
    warm_ok: bool = True

    @property
    def valid(self) -> bool:
        """Whether this gap produced an observation that can be scored.

        Three different things can go wrong and only the last is a result: the
        write failed, the read failed, or both succeeded and the provider said
        nothing about cache usage.
        """
        return self.warm_ok and self.ok and self.hit is not None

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
    def usable(self) -> list[Probe]:
        """Probes that actually observed something.

        A failed request is not an unobservable one. Conflating them lets a run
        where most probes were rejected look like a run where the provider does
        not report cache usage — and the first is a broken experiment while the
        second is a finding.
        """
        return [p for p in self.probes if p.valid]

    @property
    def failed(self) -> list[Probe]:
        """Gaps that produced no observation, from either end of the sandwich."""
        return [p for p in self.probes if not p.warm_ok or not p.ok]

    @property
    def observable(self) -> bool:
        """Whether any *successful* probe reported cache usage."""
        return any(p.hit is not None for p in self.probes if p.ok)

    def complete(self) -> bool:
        """Whether the curve can be read at all.

        A curve with holes in it is not a survival curve: a miss at 300s means
        nothing if the 120s and 240s probes never ran.
        """
        return not self.failed and len(self.usable) == len(self.probes)

    def below_floor(self, min_read_tokens: int) -> list[Probe]:
        """Probes that reported a hit too small to be a real prefix read.

        Kept separate from misses because the two mean opposite things: a miss
        says the entry expired, while a sub-floor read says the entry was never
        legible to us at all. A grid made entirely of these has measured
        nothing, and must not read as "the cache never survived".
        """
        return [p for p in self.usable if p.hit and p.cache_read < min_read_tokens]

    def significant_hits(self, min_read_tokens: int) -> list[Probe]:
        """Hits large enough to be a real prefix read.

        A handful of cached tokens against a multi-thousand-token prefix is not
        the cache working — it is a coincidental match on something small, and
        counting it as a hit would place the knee wherever that noise happened
        to land.
        """
        return [p for p in self.usable if p.hit and p.cache_read >= min_read_tokens]

    def survived_to(self) -> float | None:
        """The longest gap after which the next request still hit.

        Reported as the *observed* survival, not as "the TTL": an entry can be
        evicted early under memory pressure, so this is a lower bound on the
        mechanism and an upper bound on what you can rely on.
        """
        hits = [p.gap_s for p in self.usable if p.hit]
        return max(hits) if hits else None

    def first_miss_after(self) -> float | None:
        """The shortest gap that was observed to miss.

        Only scored over valid probes: a rejected request carries no evidence
        about the cache, and reading one as a miss invents an expiry.
        """
        misses = [p.gap_s for p in self.usable if p.hit is False]
        return min(misses) if misses else None

    def knee(self, min_read_tokens: int = 0) -> dict[str, Any]:
        hits = self.significant_hits(min_read_tokens)
        survived = max((p.gap_s for p in hits), default=None)
        missed = self.first_miss_after()
        complete = self.complete()
        # A curve with holes is not a survival curve, so the interpretation is
        # withheld rather than computed from whichever probes happened to work:
        # a miss at 300s says nothing about expiry when 120s and 240s never ran.
        # The raw probes still ship in to_dict, so nothing observed is lost —
        # what is suppressed is only the claim drawn from them.
        withheld = None if complete else "curve incomplete: not every gap produced an observation"
        return {
            "survived_to_s": survived if complete else None,
            "first_miss_at_s": missed if complete else None,
            # The true expiry sits between the two; a probe grid cannot locate
            # it more precisely than the gap between adjacent points.
            "knee_between_s": (
                [survived, missed] if complete and survived is not None and missed else None
            ),
            "observable": self.observable,
            "probes_usable": len(self.usable),
            "probes_failed": len(self.failed),
            "probes_total": len(self.probes),
            "complete": complete,
            "withheld": withheld,
            "min_read_tokens": min_read_tokens,
            "probes_below_floor": len(self.below_floor(min_read_tokens)),
        }

    def to_dict(self, min_read_tokens: int = 0) -> dict[str, Any]:
        return {
            "model": self.model, "ttl": self.ttl, "knee": self.knee(min_read_tokens),
            "probes": [
                {"gap_s": p.gap_s, "hit": p.hit if p.ok else None, "cache_read": p.cache_read,
                 "cache_write": p.cache_write, "ttft_ms": p.ttft_ms,
                 "ok": p.ok, "warm_ok": p.warm_ok, "valid": p.valid, "error": p.error}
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
        warm = await send_one(prefix, True)    # establishes the entry
        if not warm.get("ok", False):
            # The write never landed, so there is nothing at this gap to expire.
            # Waiting it out would burn the gap — up to an hour of it — to
            # measure an entry that was never created, and the resulting miss
            # would be indistinguishable from a real expiry. Record the gap as
            # void and move on.
            if on_progress:
                on_progress(f"warm failed at {gap:.0f}s, skipping the wait")
            curve.probes.append(Probe(
                gap_s=gap, hit=None, cache_read=0, cache_write=0, input_tokens=0,
                ttft_ms=None, ok=False, warm_ok=False,
                error=f"warm failed: {warm.get('error') or 'unknown'}",
            ))
            continue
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
