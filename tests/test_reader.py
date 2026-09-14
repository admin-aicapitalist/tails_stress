import pytest

from tail_stress.reader import METRIC_MAP, PERCENTILES, load_report, parse_report

# The mock server was configured with these, so the fixture's values are known
# by construction rather than merely self-consistent.
MOCK_TTFT_MS = 120.0
MOCK_ITL_MS = 15.0


def test_four_levels_parsed(mock_report_path):
    assert len(load_report(mock_report_path)) == 4


def test_every_declared_metric_is_present(mock_report_path):
    raw = load_report(mock_report_path)[0]
    assert set(raw.metrics) == set(METRIC_MAP)
    for stat in raw.metrics.values():
        assert set(PERCENTILES).issubset(stat.to_dict())


def test_latencies_match_the_configured_mock(mock_report_path):
    raw = load_report(mock_report_path)[0]
    assert raw.metrics["ttft_ms"].mean == pytest.approx(MOCK_TTFT_MS, abs=15)
    assert raw.metrics["itl_ms"].mean == pytest.approx(MOCK_ITL_MS, abs=3)


def test_request_latency_is_converted_from_seconds(mock_report_path):
    """The one unit trap: request_latency is seconds, everything near it is ms."""
    raw = load_report(mock_report_path)[0]
    e2e = raw.metrics["e2e_ms"].mean
    ttft = raw.metrics["ttft_ms"].mean
    # A 64-token response at 15ms/token is ~1s. In seconds this would be ~1.0,
    # which would look absurdly faster than TTFT alone.
    assert e2e > ttft
    assert 500 < e2e < 5000


def test_variance_scales_by_the_square_of_the_factor(mock_report_path):
    raw = load_report(mock_report_path)[0]
    stat = raw.metrics["e2e_ms"]
    assert stat.variance == pytest.approx(stat.std_dev**2, rel=1e-6)


def test_counts_come_from_request_totals_not_records(mock_report_path):
    """`bench['requests']` holds records; the counts live in metrics.request_totals."""
    raw = load_report(mock_report_path)[0]
    assert raw.counts["total"] > 0
    assert raw.counts["total"] == raw.counts["successful"] + raw.counts["errored"] + raw.counts["incomplete"]
    assert isinstance(raw.counts["successful"], int)


def test_records_carry_per_request_latencies(mock_report_path):
    raw = load_report(mock_report_path)[0]
    assert raw.records["successful"]
    row = raw.records["successful"][0]
    assert row["ttft_ms"] == pytest.approx(MOCK_TTFT_MS, abs=20)
    assert row["e2e_ms"] > row["ttft_ms"]


def test_concurrency_is_read_from_the_strategy(mock_report_path):
    conc = [raw.requested_concurrency for raw in load_report(mock_report_path)]
    assert sorted(c for c in conc if c) == [1, 2, 4, 8]


def test_missing_metric_degrades_to_null_not_zero():
    """Schema drift must produce nulls and a note, never a silent 0.0."""
    payload = {"benchmarks": [{"config": {"strategy": {"type_": "synchronous"}}, "metrics": {}, "requests": {}}]}
    raw = parse_report(payload)[0]
    assert raw.metrics["ttft_ms"].mean is None
    assert raw.metrics["ttft_ms"].percentiles["p99"] is None
    assert any("time_to_first_token_ms" in n for n in raw.notes)


def test_json_reader_agrees_with_guidellm_api(raw_report_path):
    """Cross-check the stdlib path against GuideLLM's own loader.

    This is the test that catches a GuideLLM upgrade changing the report shape
    under us: the two readers must keep agreeing, or one of them is wrong.
    """
    pytest.importorskip("guidellm")
    from tail_stress.reader import load_report_via_api

    via_json = load_report(raw_report_path)
    via_api = load_report_via_api(raw_report_path)
    assert len(via_json) == len(via_api)
    for a, b in zip(via_json, via_api):
        assert a.profile_kind == b.profile_kind
        assert a.counts == b.counts
        for name in METRIC_MAP:
            assert a.metrics[name].mean == pytest.approx(b.metrics[name].mean, rel=1e-9, nan_ok=True)
            assert a.metrics[name].percentiles["p99"] == pytest.approx(
                b.metrics[name].percentiles["p99"], rel=1e-9, nan_ok=True
            )
