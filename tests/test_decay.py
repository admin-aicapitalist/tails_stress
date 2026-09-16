"""The cache-decay probe.

Network-free: `send_one` and `sleep` are injected, so a grid spanning an hour
runs instantly and deterministically.
"""

import asyncio

import pytest

from tail_stress.server.decay import DEFAULT_GAPS_S, DecayCurve, Probe, estimate_duration_s, run_decay


def _sender(expiry_s: float, observable: bool = True):
    """A fake provider whose cache expires after `expiry_s` of idleness."""
    written: dict[str, float] = {}
    clock = {"t": 0.0}

    async def sleep(seconds: float):
        clock["t"] += seconds

    async def send_one(prefix: str, warm: bool):
        age = clock["t"] - written.get(prefix, -1e9)
        alive = prefix in written and age <= expiry_s
        written[prefix] = clock["t"]           # a read refreshes the entry
        if not observable:
            return {"hit": None, "cache_read": 0, "cache_write": 0,
                    "input_tokens": 0, "ttft_ms": 100.0, "ok": True}
        return {
            "hit": alive,
            "cache_read": 1000 if alive else 0,
            "cache_write": 0 if alive else 1000,
            "input_tokens": 50,
            "ttft_ms": 120.0 if alive else 600.0,
            "ok": True,
        }

    return send_one, sleep


def test_the_curve_finds_the_knee_between_two_probes():
    """A grid cannot locate expiry more precisely than its own spacing, and the
    result says so rather than implying a single number."""
    send, sleep = _sender(expiry_s=300)
    curve = asyncio.run(run_decay(send, gaps_s=(60, 240, 300, 360, 480), sleep=sleep))
    knee = curve.knee()
    assert knee["survived_to_s"] == 300
    assert knee["first_miss_at_s"] == 360
    assert knee["knee_between_s"] == [300, 360]


def test_a_short_gap_hits_and_a_long_gap_misses():
    send, sleep = _sender(expiry_s=300)
    curve = asyncio.run(run_decay(send, gaps_s=(30, 900), sleep=sleep))
    assert curve.probes[0].hit is True
    assert curve.probes[1].hit is False


def test_each_gap_uses_its_own_prefix():
    """Sharing one prefix would mean every probe measured an entry the previous
    probe had just refreshed — the schedule, not the cache."""
    seen: list[str] = []

    async def send_one(prefix: str, warm: bool):
        seen.append(prefix)
        return {"hit": True, "cache_read": 1, "cache_write": 0, "input_tokens": 0,
                "ttft_ms": 1.0, "ok": True}

    async def sleep(_):
        return None

    asyncio.run(run_decay(send_one, gaps_s=(30, 60, 120), sleep=sleep))
    # two calls per gap (warm + probe), three distinct prefixes
    assert len(seen) == 6
    assert len(set(seen)) == 3


def test_a_provider_that_reports_no_usage_is_marked_unobservable():
    """TTFT alone cannot distinguish a cold cache from a busy server."""
    send, sleep = _sender(expiry_s=300, observable=False)
    curve = asyncio.run(run_decay(send, gaps_s=(30, 600), sleep=sleep))
    assert curve.observable is False
    assert curve.knee()["observable"] is False
    assert curve.survived_to() is None


def test_all_hits_means_no_expiry_was_observed_not_an_infinite_ttl():
    send, sleep = _sender(expiry_s=10_000)
    curve = asyncio.run(run_decay(send, gaps_s=(30, 300), sleep=sleep))
    assert curve.survived_to() == 300
    # No miss seen, so no knee can be claimed.
    assert curve.knee()["first_miss_at_s"] is None
    assert curve.knee()["knee_between_s"] is None


def test_all_misses_reports_no_survival():
    send, sleep = _sender(expiry_s=-1)
    curve = asyncio.run(run_decay(send, gaps_s=(30, 300), sleep=sleep))
    assert curve.survived_to() is None
    assert curve.first_miss_after() == 30


def test_hit_rate_on_a_probe_counts_the_write_against_it():
    p = Probe(gap_s=0, hit=False, cache_read=0, cache_write=1000, input_tokens=0,
              ttft_ms=None, ok=True)
    assert p.hit_rate == 0.0


def test_probe_hit_rate_is_null_without_usage():
    p = Probe(gap_s=0, hit=None, cache_read=0, cache_write=0, input_tokens=0,
              ttft_ms=None, ok=True)
    assert p.hit_rate is None


def test_the_default_grid_straddles_the_documented_five_minutes():
    """The interesting structure is at the boundary, so the grid is dense there
    and coarse afterwards."""
    assert 300 in DEFAULT_GAPS_S
    near = [g for g in DEFAULT_GAPS_S if 240 <= g <= 480]
    assert len(near) >= 4


def test_duration_estimate_makes_the_cost_obvious_before_running():
    """A grid out to an hour is mostly waiting and should not be a surprise."""
    assert estimate_duration_s(DEFAULT_GAPS_S) > 3 * 3600 / 2
    assert estimate_duration_s((0, 30)) < 300


def test_serialization_carries_the_caveat_fields():
    send, sleep = _sender(expiry_s=300)
    curve = asyncio.run(run_decay(send, gaps_s=(30,), sleep=sleep, model="m", ttl="1h"))
    d = curve.to_dict()
    assert d["model"] == "m" and d["ttl"] == "1h"
    assert "observable" in d["knee"]
    assert d["probes"][0]["hit"] is True


def test_a_failed_probe_is_not_an_unobservable_one():
    """Conflating them makes a run where most probes were rejected look like a
    provider that does not report cache usage. The first is a broken
    experiment; the second is a finding."""
    curve = DecayCurve(model="m", ttl="5m", probes=[
        Probe(gap_s=30, hit=True, cache_read=5000, cache_write=0, input_tokens=10,
              ttft_ms=100.0, ok=True),
        Probe(gap_s=300, hit=None, cache_read=0, cache_write=0, input_tokens=0,
              ttft_ms=None, ok=False, error="HTTP 429"),
    ])
    assert len(curve.failed) == 1
    assert len(curve.usable) == 1
    # A successful probe did report usage, so the provider IS observable.
    assert curve.observable is True
    assert curve.complete() is False


def test_a_curve_with_holes_is_not_complete():
    """A miss at 300s means nothing if the probes before it never ran."""
    curve = DecayCurve(model="m", ttl="5m", probes=[
        Probe(gap_s=g, hit=None, cache_read=0, cache_write=0, input_tokens=0,
              ttft_ms=None, ok=False, error="HTTP 429")
        for g in (120, 240, 300)
    ])
    knee = curve.knee()
    assert knee["complete"] is False
    assert knee["probes_failed"] == 3
    assert knee["survived_to_s"] is None


def test_a_trivial_cache_read_does_not_count_as_a_hit():
    """Four cached tokens against a 7,500-token prefix is a coincidental match
    on something small, not the cache working — counting it would put the knee
    wherever that noise landed."""
    curve = DecayCurve(model="m", ttl="5m", probes=[
        Probe(gap_s=30, hit=True, cache_read=4, cache_write=0, input_tokens=7500,
              ttft_ms=700.0, ok=True),
        Probe(gap_s=60, hit=True, cache_read=6000, cache_write=0, input_tokens=1500,
              ttft_ms=200.0, ok=True),
    ])
    assert curve.knee(min_read_tokens=0)["survived_to_s"] == 60
    # With a sane floor the 4-token "hit" is excluded, and here the real one
    # still stands at 60s.
    assert len(curve.significant_hits(1000)) == 1
    assert curve.significant_hits(1000)[0].gap_s == 60


def test_a_failed_write_voids_the_gap_instead_of_scoring_it_as_a_miss():
    """If the warming request never landed there is nothing to expire, so the
    probe after it cannot be a miss. Scoring it as one would drag the knee
    toward zero on exactly the endpoints that reject most requests."""
    async def send_one(prefix: str, warm: bool):
        if warm:
            return {"hit": None, "cache_read": 0, "cache_write": 0, "input_tokens": 0,
                    "ttft_ms": None, "ok": False, "error": "HTTP 429"}
        raise AssertionError("must not probe a gap whose write failed")

    async def sleep(seconds: float):
        raise AssertionError("must not wait out a gap whose write failed")

    curve = asyncio.run(run_decay(send_one, gaps_s=(30, 300), sleep=sleep))
    assert [p.warm_ok for p in curve.probes] == [False, False]
    assert curve.usable == []
    assert len(curve.failed) == 2
    assert curve.knee()["survived_to_s"] is None
    assert curve.knee()["first_miss_at_s"] is None


def test_a_failed_write_skips_the_wait():
    """A grid out to an hour must not spend that hour measuring an entry that
    was never created."""
    waited: list[float] = []

    async def send_one(prefix: str, warm: bool):
        return {"hit": None, "cache_read": 0, "cache_write": 0, "input_tokens": 0,
                "ttft_ms": None, "ok": False, "error": "HTTP 429"}

    async def sleep(seconds: float):
        waited.append(seconds)

    asyncio.run(run_decay(send_one, gaps_s=(1800, 3900), sleep=sleep))
    assert waited == []


def test_an_incomplete_curve_withholds_the_knee_rather_than_guessing():
    """The 300s miss is real, but with 120s never run it cannot locate an
    expiry. The observation is kept; the claim drawn from it is not."""
    curve = DecayCurve(model="m", ttl="5m", probes=[
        Probe(gap_s=30, hit=True, cache_read=6000, cache_write=0, input_tokens=100,
              ttft_ms=100.0, ok=True),
        Probe(gap_s=120, hit=None, cache_read=0, cache_write=0, input_tokens=0,
              ttft_ms=None, ok=False, error="HTTP 429"),
        Probe(gap_s=300, hit=False, cache_read=0, cache_write=6000, input_tokens=100,
              ttft_ms=700.0, ok=True),
    ])
    knee = curve.knee()
    assert knee["complete"] is False
    assert knee["survived_to_s"] is None
    assert knee["first_miss_at_s"] is None
    assert knee["knee_between_s"] is None
    assert "incomplete" in knee["withheld"]
    # The raw observations survive — only the interpretation is suppressed.
    probes = curve.to_dict()["probes"]
    assert probes[0]["cache_read"] == 6000 and probes[2]["hit"] is False


def test_a_rejected_probe_carrying_a_false_hit_is_not_a_miss():
    """A transport that reports hit=False alongside a failed request must not
    be able to invent an expiry."""
    curve = DecayCurve(model="m", ttl="5m", probes=[
        Probe(gap_s=60, hit=False, cache_read=0, cache_write=0, input_tokens=0,
              ttft_ms=None, ok=False, error="HTTP 429"),
    ])
    assert curve.first_miss_after() is None


def test_sub_floor_reads_are_counted_apart_from_misses():
    """A miss says the entry expired; a four-token read says the entry was never
    legible to us. A grid made entirely of the second has measured nothing, and
    must not read as 'the cache never survived'."""
    curve = DecayCurve(model="m", ttl="5m", probes=[
        Probe(gap_s=0, hit=True, cache_read=4, cache_write=0, input_tokens=7500,
              ttft_ms=541.0, ok=True),
        Probe(gap_s=60, hit=True, cache_read=4, cache_write=0, input_tokens=7500,
              ttft_ms=1009.0, ok=True),
    ])
    knee = curve.knee(min_read_tokens=256)
    assert knee["complete"] is True          # every gap did produce an observation
    assert knee["probes_below_floor"] == 2
    assert knee["survived_to_s"] is None     # but none of them was a real hit
    assert knee["first_miss_at_s"] is None   # and none was a miss either
