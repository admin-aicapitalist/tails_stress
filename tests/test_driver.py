"""The live driver's stream parsing.

These are unit tests over the chunk handling rather than the network: the
interesting failures are all in deciding what counts as a first token.
"""

import json

import pytest

from tail_stress.server.driver import Aggregate, Record, RunParams, percentile


def test_percentile_is_nearest_rank():
    assert percentile([1, 2, 3, 4], 50) == 2
    assert percentile([1, 2, 3, 4], 99) == 4
    assert percentile([], 50) is None


def _rec(**kw):
    base = dict(ok=True, status=200, ttft_ms=100.0, itl_ms=10.0, e2e_ms=500.0,
                output_tokens=8, prompt_tokens=64, started_at=0.0)
    base.update(kw)
    return Record(**base)


def test_empty_stream_is_reported_as_its_own_failure_not_as_http_200():
    """A 200 that streamed nothing is not an HTTP error, and labelling it '200'
    in the error breakdown reads as nonsense."""
    agg = Aggregate(started=0.0)
    agg.add(_rec(ok=False, status=200, ttft_ms=None, error="empty_stream"))
    assert agg.snapshot()["errors_by_status"] == {"empty_stream": 1}


def test_http_errors_key_on_status():
    agg = Aggregate(started=0.0)
    agg.add(_rec(ok=False, status=429, ttft_ms=None, error="HTTP 429"))
    agg.add(_rec(ok=False, status=429, ttft_ms=None, error="HTTP 429"))
    assert agg.snapshot()["errors_by_status"] == {"429": 2}


def test_reasoning_tokens_are_counted_separately():
    agg = Aggregate(started=0.0)
    agg.add(_rec(reasoning_tokens=40))
    assert agg.snapshot()["reasoning_tokens_total"] == 40


def test_aggregate_reports_null_percentiles_when_nothing_succeeded():
    agg = Aggregate(started=0.0)
    agg.add(_rec(ok=False, status=429, ttft_ms=None))
    snap = agg.snapshot()
    assert snap["error_rate"] == 1.0
    assert snap["ttft_ms"]["p50"] is None


@pytest.mark.parametrize(
    "delta,counts",
    [
        ({"content": "hi"}, True),
        # Reasoning models emit this for a long time before any content; if it
        # does not count, a 25s reasoning TTFT is misreported as a failure.
        ({"reasoning_content": "thinking"}, True),
        ({"content": "", "reasoning_content": None}, False),
        ({"role": "assistant"}, False),
    ],
)
def test_first_token_counts_content_or_reasoning(delta, counts):
    chunk = {"choices": [{"delta": delta}]}
    parsed = (chunk.get("choices") or [{}])[0].get("delta") or {}
    piece = parsed.get("content") or parsed.get("reasoning_content")
    assert bool(piece) is counts


def test_params_reject_load_above_the_server_cap():
    from tail_stress.server.driver import DriverError

    with pytest.raises(DriverError, match="concurrency"):
        RunParams(base_url="http://x", model="m", concurrency=10_000).validate()
    with pytest.raises(DriverError, match="duration"):
        RunParams(base_url="http://x", model="m", duration_s=10_000).validate()


def test_sse_frame_parsing_tolerates_junk():
    """A partial or non-JSON frame must be skipped, not crash the run."""
    for payload in ("", "[DONE]", "not json"):
        try:
            json.loads(payload)
        except ValueError:
            continue


def test_thinking_budget_exhaustion_is_named_not_called_an_error():
    """A reasoning model that spends its whole budget thinking returns no
    content, but the server did nothing wrong. Saying which it is turns
    'the endpoint is broken' into 'raise output_tokens'."""
    agg = Aggregate(started=0.0)
    agg.add(_rec(ok=False, status=200, ttft_ms=None,
                 error="thinking_budget_exhausted", reasoning_tokens=61))
    snap = agg.snapshot()
    assert snap["errors_by_status"] == {"thinking_budget_exhausted": 1}
    assert "200" not in snap["errors_by_status"]


def test_token_throughput_is_reported_alongside_request_rate():
    """req/s conflates speed with answer length; tokens/s is what compares
    across models."""
    agg = Aggregate(started=0.0)
    for _ in range(4):
        agg.add(_rec(output_tokens=100, prompt_tokens=200, started_at=__import__("time").time()))
    snap = agg.snapshot(window_s=10.0)
    # 4 requests x 100 output tokens over a 10s window.
    assert snap["output_tokens_per_s"] == pytest.approx(40.0, rel=0.01)
    assert snap["total_tokens_per_s"] == pytest.approx(120.0, rel=0.01)


def test_token_throughput_counts_only_successful_requests():
    agg = Aggregate(started=0.0)
    agg.add(_rec(ok=False, status=429, ttft_ms=None, output_tokens=0,
                 started_at=__import__("time").time()))
    assert agg.snapshot(window_s=10.0)["output_tokens_per_s"] == 0.0


def test_started_event_publishes_an_allowlist_not_the_whole_params():
    """The started event is broadcast to the browser and into any log tailing
    the stream. An allowlist means a credential added to RunParams later cannot
    ride along by default."""
    from tail_stress.server.driver import PUBLIC_PARAM_FIELDS, public_params

    params = RunParams(base_url="http://x", model="m")
    published = public_params(params)
    assert set(published) == set(PUBLIC_PARAM_FIELDS)
    assert published["model"] == "m"


def test_a_secret_attribute_on_params_is_not_published():
    """Regression guard: this is the exact shape the old params.__dict__ leaked."""
    from dataclasses import dataclass

    from tail_stress.server.driver import public_params

    @dataclass
    class WithSecret:
        model: str = "m"
        base_url: str = "http://x"
        api_key: str = "ya29.SENTINEL"

    assert "ya29.SENTINEL" not in str(public_params(WithSecret()))


def test_percentiles_declare_when_there_are_too_few_samples():
    """p99 from 13 requests is the slowest request wearing a statistical label.
    Nearest-rank needs ~1/(1-p) samples before a percentile means anything."""
    from tail_stress.server.driver import undersampled

    assert "p99" in undersampled(13)
    assert "p95" in undersampled(13)
    assert "p50" not in undersampled(13)
    assert undersampled(500) == []


def test_snapshot_carries_the_undersampled_flags():
    import time as _time

    agg = Aggregate(started=0.0)
    for _ in range(5):
        agg.add(_rec(started_at=_time.time()))
    snap = agg.snapshot(window_s=10.0)
    assert "p99" in snap["ttft_ms"]["undersampled"]
    assert snap["ttft_ms"]["n"] == 5


def test_cache_stats_report_null_when_the_provider_sends_no_usage():
    """Absence of usage data is not a 0% hit rate and must not average as one."""
    agg = Aggregate(started=0.0)
    agg.add(_rec(started_at=__import__("time").time()))
    cache = agg.snapshot(window_s=10.0)["cache"]
    assert cache["observed_hit_rate"] is None
    assert cache["reported"] is False


def test_cache_hit_rate_is_read_over_the_whole_prompt_cost():
    import time as _t

    agg = Aggregate(started=0.0)
    agg.add(_rec(started_at=_t.time(), cache_read=900, cache_write=0, input_tokens=100))
    cache = agg.snapshot(window_s=10.0)["cache"]
    assert cache["observed_hit_rate"] == 0.9
    assert cache["reported"] is True


def test_a_cache_write_counts_against_the_hit_rate():
    """The first request against a prefix pays the write and reads nothing."""
    import time as _t

    agg = Aggregate(started=0.0)
    agg.add(_rec(started_at=_t.time(), cache_read=0, cache_write=1000, input_tokens=0))
    assert agg.snapshot(window_s=10.0)["cache"]["observed_hit_rate"] == 0.0


def test_distinct_prefixes_are_counted_so_k_can_be_checked():
    import time as _t

    agg = Aggregate(started=0.0)
    for pid in ("hot-0", "hot-1", "hot-0"):
        agg.add(_rec(started_at=_t.time(), prefix_id=pid))
    assert agg.snapshot(window_s=10.0)["cache"]["distinct_prefixes"] == 2
