"""Arrival schedules and prefix reuse.

Pure functions with a seeded RNG, so these are deterministic and need no clock.
"""

import random

import pytest

from tail_stress.server.workload import (
    Phase, build_schedule, choose_prefix, expected_hit_rate, observed_hit_rate,
    phase_arrivals, summarize, total_duration,
)


def test_a_phase_needs_a_positive_rate_unless_it_is_idle():
    Phase("idle", 60)  # no rate required
    with pytest.raises(ValueError, match="positive rate"):
        Phase("steady", 60, rate=0)


@pytest.mark.parametrize("rho", [-0.1, 1.1])
def test_rho_must_be_a_probability(rho):
    with pytest.raises(ValueError, match="rho"):
        Phase("steady", 10, rate=1, rho=rho)


def test_idle_sends_nothing_at_all():
    """The gap is the experiment: a prefix must be able to sit untouched."""
    assert phase_arrivals(Phase("idle", 300), random.Random(1)) == []


def test_arrival_count_tracks_the_requested_rate():
    """Open loop: offered rate is an input, not whatever the server allows."""
    times = phase_arrivals(Phase("steady", 100, rate=10), random.Random(7))
    assert 850 < len(times) < 1150          # Poisson noise around 1000
    assert all(0 <= t <= 100 for t in times)


def test_constant_arrivals_are_evenly_spaced():
    times = phase_arrivals(Phase("steady", 10, rate=5, arrival="constant"), random.Random(1))
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert all(abs(g - 0.2) < 1e-9 for g in gaps)


def test_poisson_arrivals_are_not_evenly_spaced():
    """Bursts and gaps should emerge from the process, not be imposed."""
    times = phase_arrivals(Phase("steady", 60, rate=5), random.Random(3))
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert max(gaps) > 3 * min(gaps)


def test_a_ramp_speeds_up_across_the_phase():
    times = phase_arrivals(Phase("ramp", 60, rate=1, rate_end=20), random.Random(5))
    first_half = [t for t in times if t < 30]
    second_half = [t for t in times if t >= 30]
    assert len(second_half) > 3 * len(first_half)


def test_schedule_is_ordered_and_spans_every_phase():
    prog = [Phase("warm", 5, rate=2, reported=False), Phase("idle", 10),
            Phase("steady", 20, rate=4)]
    sched = build_schedule(prog, seed=11)
    assert sched == sorted(sched, key=lambda r: r.at)
    # Nothing scheduled inside the idle window.
    assert not any(5 <= r.at < 15 for r in sched)
    assert total_duration(prog) == 35


def test_schedule_is_deterministic_under_a_seed():
    prog = [Phase("steady", 20, rate=5, rho=0.5, k=4)]
    a = [(r.at, r.prefix_id) for r in build_schedule(prog, seed=99)]
    b = [(r.at, r.prefix_id) for r in build_schedule(prog, seed=99)]
    assert a == b


def test_warm_phases_are_generated_but_not_reported():
    prog = [Phase("warm", 10, rate=5, reported=False), Phase("steady", 10, rate=5)]
    s = summarize(prog, seed=2)
    assert s["requests_reported"] < s["requests_total"]


# --- prefix reuse ----------------------------------------------------------


def test_rho_one_reuses_only_hot_prefixes():
    rng = random.Random(1)
    phase = Phase("steady", 10, rate=1, rho=1.0, k=4)
    picks = {choose_prefix(phase, rng, i) for i in range(200)}
    assert all(p.startswith("hot-") for p in picks)
    assert len(picks) <= 4


def test_rho_zero_never_reuses():
    """Every request a distinct prefix — the floor on what caching can do."""
    rng = random.Random(1)
    phase = Phase("steady", 10, rate=1, rho=0.0, k=8)
    picks = [choose_prefix(phase, rng, i) for i in range(50)]
    assert all(p.startswith("cold-") for p in picks)
    assert len(set(picks)) == 50


def test_k_bounds_the_hot_set():
    rng = random.Random(4)
    phase = Phase("steady", 10, rate=1, rho=1.0, k=32)
    hot = {choose_prefix(phase, rng, i) for i in range(2000)}
    assert len(hot) == 32


def test_intermediate_rho_mixes_both():
    rng = random.Random(6)
    phase = Phase("steady", 10, rate=1, rho=0.5, k=2)
    picks = [choose_prefix(phase, rng, i) for i in range(400)]
    hot = sum(1 for p in picks if p.startswith("hot-"))
    assert 150 < hot < 250          # ~50%


# --- hit-rate reconciliation ----------------------------------------------


def test_observed_hit_rate_is_read_over_everything():
    assert observed_hit_rate(cache_read=90, cache_write=5, uncached=5) == 0.9


def test_observed_hit_rate_is_null_with_no_tokens_not_zero():
    """Absence of data is not a 0% hit rate, and must not be averaged as one."""
    assert observed_hit_rate(0, 0, 0) is None


def test_intended_hit_rate_is_reported_for_comparison():
    """A cell whose intended and observed rates disagree is invalid, so the
    intended figure has to travel alongside the measurement."""
    assert expected_hit_rate(Phase("steady", 10, rate=1, rho=0.75, k=8)) == 0.75
