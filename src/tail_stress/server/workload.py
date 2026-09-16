"""Arrival schedules and prompt reuse — the two things a closed loop cannot express.

**Open loop.** `sleep(); call; sleep(); call` cannot overload anything: when the
server slows, the client waits, so offered load silently falls to whatever the
server can absorb. That is self-throttling, not a benchmark. Here the arrival
times are generated up front and a request fires on schedule whether or not its
predecessors have returned, so offered rate is an input rather than an outcome.

**Phases.** Real traffic is bursts with gaps, and the gaps are where prefix
caches die. A run is therefore a program of phases, and `idle` — a phase that
sends nothing at all — is a first-class member, because the question "how long
can a prefix sit before the next request pays a cold miss" is unaskable without
one.

**Prefix reuse.** Two independent knobs govern cache behaviour:
  rho  the probability a request reuses a hot prefix rather than a fresh one
  k    how many distinct prefixes are in rotation
rho=1, k=1 is every request byte-identical — maximally cache-friendly and the
least informative point in the space. rho=0 is every request unique. Both are
set explicitly so that intended and observed hit rates can be compared; a cell
where they disagree is invalid rather than merely surprising.
"""

import math
import random
from dataclasses import dataclass, field
from typing import Iterator, Literal

Arrival = Literal["poisson", "constant"]
PhaseKind = Literal["warm", "steady", "ramp", "burst", "idle", "recovery"]


@dataclass(frozen=True)
class Phase:
    kind: PhaseKind
    duration_s: float
    rate: float = 0.0           # requests/second; ignored for idle
    rate_end: float | None = None  # ramp target; None means constant
    arrival: Arrival = "poisson"
    rho: float = 1.0
    k: int = 1
    reported: bool = True       # warm phases establish cache state, not data

    def __post_init__(self) -> None:
        if self.duration_s <= 0:
            raise ValueError("phase duration must be positive")
        if not 0.0 <= self.rho <= 1.0:
            raise ValueError("rho must be in [0, 1]")
        if self.k < 1:
            raise ValueError("k must be at least 1")
        if self.kind != "idle" and self.rate <= 0:
            raise ValueError(f"{self.kind} phase needs a positive rate")


def _rate_at(phase: Phase, t: float) -> float:
    """Instantaneous rate, linear across a ramp."""
    if phase.rate_end is None or phase.duration_s <= 0:
        return phase.rate
    return phase.rate + (phase.rate_end - phase.rate) * (t / phase.duration_s)


def phase_arrivals(phase: Phase, rng: random.Random, offset: float = 0.0) -> list[float]:
    """Arrival times for one phase, as absolute offsets from run start.

    Poisson arrivals come from exponential inter-arrival gaps, which is what
    makes bursts and gaps appear naturally rather than being imposed. A ramp
    integrates the changing rate by stepping with the instantaneous value —
    close enough for a load generator and far simpler than inverting the
    cumulative intensity.
    """
    if phase.kind == "idle":
        return []

    times: list[float] = []
    t = 0.0
    while t < phase.duration_s:
        rate = max(_rate_at(phase, t), 1e-9)
        gap = rng.expovariate(rate) if phase.arrival == "poisson" else 1.0 / rate
        t += gap
        if t < phase.duration_s:
            times.append(offset + t)
    return times


@dataclass
class ScheduledRequest:
    at: float
    phase: Phase
    prefix_id: str
    index: int


def build_schedule(phases: list[Phase], seed: int = 42) -> list[ScheduledRequest]:
    """The whole run's arrival schedule, generated before any request is sent."""
    rng = random.Random(seed)
    out: list[ScheduledRequest] = []
    offset = 0.0
    counter = 0
    for phase in phases:
        for at in phase_arrivals(phase, rng, offset):
            out.append(ScheduledRequest(
                at=at, phase=phase, prefix_id=choose_prefix(phase, rng, counter), index=counter
            ))
            counter += 1
        offset += phase.duration_s
    out.sort(key=lambda r: r.at)
    return out


def choose_prefix(phase: Phase, rng: random.Random, counter: int) -> str:
    """Pick a cacheable prefix for one request.

    With probability rho the request reuses one of k hot prefixes; otherwise it
    gets a fresh one that has never been seen and cannot hit any cache.
    """
    if phase.rho >= 1.0 or rng.random() < phase.rho:
        return f"hot-{rng.randrange(phase.k)}"
    return f"cold-{counter}"


def expected_hit_rate(phase: Phase) -> float:
    """What the hit rate should be if caching works as documented.

    Reported beside the observed rate: a gap between them means either the cache
    is not being exercised the way the phase intends, or the provider is not
    caching what we think it is. Either way the cell is not reportable until the
    difference is explained.

    The first request against each hot prefix necessarily misses, so with n
    requests the ceiling is rho * (1 - k/n_hot) rather than rho.
    """
    return phase.rho


def observed_hit_rate(cache_read: int, cache_write: int, uncached: int) -> float | None:
    total = cache_read + cache_write + uncached
    return (cache_read / total) if total else None


def total_duration(phases: list[Phase]) -> float:
    return sum(p.duration_s for p in phases)


def summarize(phases: list[Phase], seed: int = 42) -> dict:
    """What a program will do, before it does it — for a dry run."""
    schedule = build_schedule(phases, seed)
    reported = [r for r in schedule if r.phase.reported]
    return {
        "phases": len(phases),
        "duration_s": total_duration(phases),
        "requests_total": len(schedule),
        "requests_reported": len(reported),
        "idle_s": sum(p.duration_s for p in phases if p.kind == "idle"),
        "peak_rate": max((p.rate_end or p.rate) for p in phases if p.kind != "idle") if any(p.kind != "idle" for p in phases) else 0.0,
        "distinct_prefixes": len({r.prefix_id for r in schedule}),
    }
