"""The decay probe bound to a live endpoint.

The grid logic is covered network-free in test_decay.py. What is covered here
is the seam: how one request's outcome becomes a cache observation, and how the
endpoint refuses a grid it cannot honestly walk.
"""

import asyncio

import pytest
from fastapi.testclient import TestClient

from tail_stress.server import driver
from tail_stress.server.app import app
from tail_stress.server.driver import (
    DEFAULT_MIN_READ_TOKENS,
    Record,
    RunParams,
    probe_from_record,
    run_decay_live,
)


def _record(**kw) -> Record:
    base = dict(ok=True, status=200, ttft_ms=100.0, itl_ms=1.0, e2e_ms=200.0,
                output_tokens=8, prompt_tokens=100)
    return Record(**{**base, **kw})


# --- reading one request as a cache observation -----------------------------

def test_a_failed_request_is_not_a_miss():
    """A rejected request carries no evidence about the cache. Scoring it as a
    miss would manufacture an expiry out of a 429."""
    p = probe_from_record(_record(ok=False, status=429, ttft_ms=None, error=None))
    assert p["ok"] is False
    assert p["hit"] is None
    assert "429" in p["error"]


def test_a_provider_that_reports_no_usage_is_unknowable_not_a_miss():
    """Silence about cache usage is not evidence of a cold cache — Cloudflare
    reports none at all and its hit rate is simply not observable."""
    p = probe_from_record(_record(cache_read=0, cache_write=0, input_tokens=0))
    assert p["ok"] is True
    assert p["hit"] is None


def test_cached_tokens_read_means_a_hit():
    p = probe_from_record(_record(cache_read=6000, cache_write=0, input_tokens=100))
    assert p["hit"] is True and p["cache_read"] == 6000


def test_a_write_with_no_read_is_a_miss():
    """The entry had to be created, so it was not there to read."""
    p = probe_from_record(_record(cache_read=0, cache_write=6000, input_tokens=100))
    assert p["hit"] is False


def test_input_tokens_alone_still_counts_as_reported():
    """A provider that reports input tokens but no cache fields has told us the
    prefix was not read — that is a miss, not silence."""
    p = probe_from_record(_record(cache_read=0, cache_write=0, input_tokens=7500))
    assert p["hit"] is False


# --- the live walk ----------------------------------------------------------

def _params(**kw) -> RunParams:
    return RunParams(base_url="http://mock", model="m", family="retrieval", **kw)


def test_the_live_walk_reports_a_curve(monkeypatch):
    """Each gap gets a warm and a probe, and the finished event carries the
    curve rather than a bare number."""
    sent: list[str] = []

    async def fake_request(client, params, token, spec, prefix_id=""):
        sent.append(prefix_id)
        # Second call for a prefix reads what the first wrote.
        first = sent.count(prefix_id) == 1
        return _record(cache_read=0 if first else 6000,
                       cache_write=6000 if first else 0, input_tokens=100)

    monkeypatch.setattr(driver, "_one_request", fake_request)

    async def go():
        stop = asyncio.Event()
        out = []
        # A short gap: the grid semantics are covered network-free, and this
        # walk uses real time, so a 30s gap would buy nothing but 30s.
        async for ev in run_decay_live(_params(), lambda: _token(), stop, gaps_s=(0, 1)):
            out.append(ev)
        return out

    async def _token():
        return "t"

    events = asyncio.run(go())
    kinds = [e["type"] for e in events]
    assert kinds[0] == "started" and kinds[-1] == "finished"
    curve = events[-1]["curve"]
    assert len(curve["probes"]) == 2
    assert curve["knee"]["complete"] is True
    assert curve["knee"]["survived_to_s"] == 1


def test_a_rejected_warm_does_not_spend_the_gap(monkeypatch):
    """The whole point of skipping: an hour-long gap must not be spent
    measuring an entry that was never written."""
    async def fake_request(client, params, token, spec, prefix_id=""):
        return _record(ok=False, status=429, ttft_ms=None)

    monkeypatch.setattr(driver, "_one_request", fake_request)

    async def _token():
        return "t"

    async def go():
        stop = asyncio.Event()
        out = []
        async for ev in run_decay_live(_params(), lambda: _token(), stop, gaps_s=(1800, 3600)):
            out.append(ev)
        return out

    # Real asyncio.sleep is in play; if the gap were honoured this would hang.
    events = asyncio.run(asyncio.wait_for(go(), timeout=10))
    curve = events[-1]["curve"]
    assert curve["knee"]["probes_failed"] == 2
    assert curve["knee"]["complete"] is False
    assert curve["knee"]["survived_to_s"] is None
    assert all(p["warm_ok"] is False for p in curve["probes"])


def test_an_oversized_grid_is_refused_before_it_starts():
    async def _token():
        return "t"

    async def go():
        stop = asyncio.Event()
        async for _ in run_decay_live(_params(), lambda: _token(), stop, gaps_s=(10 * 3600,)):
            pass

    with pytest.raises(driver.DriverError, match="cap"):
        asyncio.run(go())


# --- the endpoint -----------------------------------------------------------

def _start(body: dict):
    payload = {"provider": "openai_compatible", "base_url": "http://mock",
               "auth_mode": "none", "model": "m", "request_format": "/chat/completions"}
    return TestClient(app).post("/api/decay", json={**payload, **body})


def test_the_endpoint_returns_a_run_id_and_the_cost_up_front():
    """A grid is mostly waiting, so the caller is told what it will cost before
    committing to it."""
    r = _start({"gaps_s": [0, 30, 60]})
    assert r.status_code == 200
    body = r.json()
    assert body["run_id"] and body["gaps_s"] == [0, 30, 60]
    assert body["estimated_duration_s"] > 90


def test_the_endpoint_defaults_to_the_documented_grid_and_a_read_floor():
    body = _start({}).json()
    assert 300 in body["gaps_s"]
    r = TestClient(app).post("/api/decay", json={
        "provider": "openai_compatible", "base_url": "http://mock",
        "auth_mode": "none", "model": "m"})
    assert r.status_code == 200


@pytest.mark.parametrize("gaps,reason", [
    ([], "empty"),
    ([-30, 60], "non-negative"),
    ([300, 60], "ascending"),
    ([10 * 3600], "cap"),
])
def test_a_grid_that_cannot_be_read_is_refused(gaps, reason):
    """An unsorted or negative grid produces a curve that reads as noise, and an
    oversized one is a bill. Better to refuse than to return an unreadable
    survival curve hours later."""
    r = _start({"gaps_s": gaps})
    assert r.status_code == 400


def test_the_read_floor_is_configurable_and_defaults_above_the_noise():
    """Four cached tokens against a 7,500-token prefix once read as a hit; the
    default floor exists to keep that from defining a knee."""
    assert DEFAULT_MIN_READ_TOKENS > 4


# --- the CLI ----------------------------------------------------------------

def test_the_cli_dry_run_shows_the_cost_without_sending(capsys):
    """A three-hour grid must be previewable: an hour-long gap looks identical
    to a hung process, so the cost is stated before anything is spent."""
    from tail_stress.cli import main

    rc = main(["decay", "--model", "m", "--provider", "openai_compatible",
               "--base-url", "http://mock", "--gaps", "0,30,300", "--dry-run"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "dry run" in out and "6 requests" in out


def test_the_cli_refuses_a_grid_that_cannot_be_read(capsys):
    """Survival is only interpretable against increasing idleness, so an
    unsorted grid is refused rather than walked into an unreadable curve."""
    from tail_stress.cli import main

    rc = main(["decay", "--model", "m", "--provider", "openai_compatible",
               "--base-url", "http://mock", "--gaps", "300,30", "--dry-run"])
    assert rc == 2
    assert "ascending" in capsys.readouterr().err


def test_the_cli_never_appends_a_verb_to_the_anthropic_vertex_route(capsys):
    """The Vertex Anthropic URL already ends in :streamRawPredict; appending
    /chat/completions returns a 404 that reads like a wrong model id."""
    from tail_stress.cli import main

    rc = main(["decay", "--model", "claude-haiku-4-5", "--provider", "anthropic_vertex",
               "--region", "europe-west1", "--project", "p", "--gaps", "0", "--dry-run"])
    out = capsys.readouterr().out
    assert rc == 0
    assert out.rstrip().count("streamRawPredict") == 1
    assert "/chat/completions" not in out


def test_the_cli_refuses_cloudflare_without_a_credential(capsys):
    """An unauthenticated target 401s on every request, which a decay grid would
    otherwise record faithfully as an hour of cache misses."""
    from tail_stress.cli import main

    rc = main(["decay", "--model", "@cf/openai/gpt-oss-20b", "--provider", "cloudflare",
               "--account-id", "acct", "--gaps", "0"])
    assert rc == 2
    assert "api-key-env" in capsys.readouterr().err


def test_a_literal_key_is_never_accepted_as_a_credential(capsys, monkeypatch):
    """Only the *name* of an environment variable is taken, so a key typed on
    the command line is looked up as a name, found empty, and refused — it can
    never reach the wire. (argparse resolves --api-key to --api-key-env by
    prefix, which is why this path has to fail closed rather than not exist.)"""
    from tail_stress.cli import main

    monkeypatch.delenv("cf-token-value", raising=False)
    rc = main(["decay", "--model", "m", "--provider", "cloudflare",
               "--account-id", "a", "--api-key", "cf-token-value", "--gaps", "0"])
    assert rc == 2
    assert "is empty" in capsys.readouterr().err
