"""Unattended runs: authorisation, caps, budget and overlap.

Everything an interactive run gets from a human watching it has to be a rule
here instead.
"""

import asyncio
from datetime import datetime, timezone

import pytest

from tail_stress.server import scheduled as sched
from tail_stress.server.store import MemoryRunStore, build_live_record, index_entry

NOW = datetime(2026, 9, 16, 12, 0, tzinfo=timezone.utc)


# --- authorisation ---------------------------------------------------------


def test_a_request_with_no_iap_identity_is_refused():
    """Reaching the endpoint means IAP allowed it; it does not mean the
    scheduler sent it."""
    with pytest.raises(sched.ScheduleError, match="no IAP identity"):
        sched.verify_caller({}, expected_sa="sched@example.com")


def test_a_human_with_dashboard_access_cannot_trigger_a_scheduled_run():
    headers = {sched.IAP_EMAIL_HEADER: "accounts.google.com:person@example.com"}
    with pytest.raises(sched.ScheduleError, match="not the scheduler account"):
        sched.verify_caller(headers, expected_sa="sched@example.com")


def test_the_scheduler_account_is_accepted():
    headers = {sched.IAP_EMAIL_HEADER: "accounts.google.com:sched@example.com"}
    assert sched.verify_caller(headers, expected_sa="sched@example.com") == "sched@example.com"


def test_verification_can_be_disabled_for_local_use_but_not_by_default():
    assert sched.verify_caller({}, require=False) == "unverified"


# --- caps ------------------------------------------------------------------


def test_scheduled_caps_are_tighter_than_interactive_ones():
    from tail_stress.server.driver import MAX_CONCURRENCY, MAX_DURATION_S

    assert sched.SCHEDULED_MAX_CONCURRENCY < MAX_CONCURRENCY
    assert sched.SCHEDULED_MAX_DURATION_S < MAX_DURATION_S


def test_over_cap_values_are_clamped_not_rejected():
    """A refusal every hour is a silent outage; clamping still yields data."""
    out = sched.clamp({"concurrency": 64, "duration_s": 300})
    assert out["concurrency"] == sched.SCHEDULED_MAX_CONCURRENCY
    assert out["duration_s"] == sched.SCHEDULED_MAX_DURATION_S


def test_clamping_leaves_reasonable_values_alone():
    out = sched.clamp({"concurrency": 2, "duration_s": 30})
    assert (out["concurrency"], out["duration_s"]) == (2, 30)


# --- budget ----------------------------------------------------------------


def _entry(day: str, tokens: int):
    return {"created_utc": f"{day}T03:00:00Z", "tokens_total": str(tokens), "run_id": "x"}


def test_only_todays_runs_count_toward_the_daily_budget():
    entries = [_entry("2026-09-16", 100), _entry("2026-09-15", 999_999)]
    assert sched.tokens_used_today(entries, NOW) == 100


def test_budget_blocks_when_the_projection_would_exceed_it():
    entries = [_entry("2026-09-16", 900)]
    with pytest.raises(sched.BudgetExceeded, match="daily token budget"):
        sched.check_budget(entries, projected=200, budget=1000, now=NOW)


def test_budget_allows_a_run_that_fits():
    sched.check_budget([_entry("2026-09-16", 500)], projected=200, budget=1000, now=NOW)


def test_a_zero_budget_means_unlimited_not_blocked():
    sched.check_budget([_entry("2026-09-16", 10**9)], projected=10**9, budget=0, now=NOW)


def test_malformed_metadata_does_not_crash_the_budget_check():
    entries = [{"created_utc": "2026-09-16T00:00:00Z", "tokens_total": "not-a-number"}]
    assert sched.tokens_used_today(entries, NOW) == 0


def test_projection_is_generous_rather_than_optimistic():
    """A budget guard that under-estimates is not a guard."""
    p = {"concurrency": 4, "duration_s": 30, "prompt_tokens": 256, "output_tokens": 512}
    assert sched.projected_tokens(p) == 4 * 30 * 768


# --- overlap ---------------------------------------------------------------


def test_a_second_tick_is_skipped_while_the_first_holds_the_lock():
    store = MemoryRunStore()

    async def run():
        first = await store.acquire("schedule-a", ttl_s=60)
        second = await store.acquire("schedule-a", ttl_s=60)
        return first, second

    first, second = asyncio.run(run())
    assert first is True
    assert second is False


def test_a_released_lock_can_be_retaken():
    store = MemoryRunStore()

    async def run():
        await store.acquire("s", ttl_s=60)
        await store.release("s")
        return await store.acquire("s", ttl_s=60)

    assert asyncio.run(run()) is True


def test_an_expired_lock_does_not_wedge_the_schedule_forever():
    """A process that dies mid-run must not block every future tick."""
    store = MemoryRunStore()

    async def run():
        await store.acquire("s", ttl_s=-1)  # already expired
        return await store.acquire("s", ttl_s=60)

    assert asyncio.run(run()) is True


# --- stored records --------------------------------------------------------


def test_a_live_record_declares_its_own_schema_and_why():
    record = build_live_record(run_id="r1", params={"model": "m"}, stats={},
                               created_utc="2026-09-16T12:00:00Z")
    assert record["schema_version"] == "tail_stress.live/1"
    assert record["schema_version"] != "tail_stress.summary/1"
    assert any("not comparable" in n.lower() for n in record["notes"])


def test_the_index_entry_stays_scalar_for_gcs_metadata():
    """GCS caps custom object metadata, so series and notes must stay out."""
    record = build_live_record(run_id="r1", params={"model": "m"},
                               stats={"error_rate": 0.1, "ttft_ms": {"p50": 1.0}},
                               series=[{"t": i} for i in range(500)],
                               created_utc="2026-09-16T12:00:00Z")
    entry = index_entry(record)
    assert all(isinstance(v, str) for v in entry.values())
    assert "series" not in entry and "notes" not in entry
    assert len(str(entry)) < 2000


def test_store_round_trip_and_ordering():
    store = MemoryRunStore()

    async def run():
        for i, day in enumerate(["2026-09-14", "2026-09-16", "2026-09-15"]):
            await store.put(build_live_record(
                run_id=f"r{i}", params={"model": "m"}, stats={},
                created_utc=f"{day}T12:00:00Z"))
        return await store.list(), await store.get("r1")

    entries, one = asyncio.run(run())
    assert [e["created_utc"][:10] for e in entries] == ["2026-09-16", "2026-09-15", "2026-09-14"]
    assert one["run_id"] == "r1"


def test_getting_an_unknown_run_is_none_not_an_error():
    assert asyncio.run(MemoryRunStore().get("nope")) is None


# --- the endpoint itself ---------------------------------------------------


def test_the_endpoint_runs_stores_and_reports(monkeypatch):
    """Full path against the in-memory store: trigger, persist, read back."""
    from fastapi.testclient import TestClient

    from tail_stress.server import app as mod

    client = TestClient(mod.app)
    body = {
        "schedule_id": "nightly",
        "params": {
            "provider": "openai_compatible", "auth_mode": "none",
            "base_url": "http://127.0.0.1:1/v1", "model": "m",
            "concurrency": 1, "duration_s": 1, "prompt_tokens": 8, "output_tokens": 8,
        },
    }
    r = client.post("/api/scheduled/run", json=body)
    # The target is unreachable, so every request errors — but the run completes
    # and is stored, which is the behaviour under test.
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]

    history = client.get("/api/history").json()
    assert any(e["run_id"] == run_id for e in history["runs"])
    stored = client.get(f"/api/history/{run_id}").json()
    assert stored["schema_version"] == "tail_stress.live/1"
    assert stored["schedule_id"] == "nightly"


def test_the_endpoint_refuses_an_unknown_run_id():
    from fastapi.testclient import TestClient

    from tail_stress.server.app import app

    assert TestClient(app).get("/api/history/does-not-exist").status_code == 404


def test_a_budget_refusal_is_persisted_so_it_is_not_a_silent_skip(monkeypatch):
    from fastapi.testclient import TestClient

    from tail_stress.server import app as mod

    monkeypatch.setattr(mod.sched, "DAILY_TOKEN_BUDGET", 1)
    client = TestClient(mod.app)
    r = client.post("/api/scheduled/run", json={
        "schedule_id": "greedy",
        "params": {"provider": "openai_compatible", "auth_mode": "none",
                   "base_url": "http://127.0.0.1:1/v1", "model": "m",
                   "concurrency": 2, "duration_s": 5,
                   "prompt_tokens": 256, "output_tokens": 256},
    })
    assert r.status_code == 429
    skipped = [e for e in client.get("/api/history").json()["runs"] if e["kind"] == "skipped"]
    assert skipped, "a refused run must be visible, not silent"
