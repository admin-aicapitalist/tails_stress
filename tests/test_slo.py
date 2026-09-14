from tail_stress.slo import evaluate


def _rec(ttft, tpot=10.0, e2e=1000.0):
    return {"ttft_ms": ttft, "tpot_ms": tpot, "e2e_ms": e2e}


SLO = {"ttft_ms": 300, "tpot_ms": 40, "e2el_ms": 20000}


def test_all_conforming():
    records = {"successful": [_rec(100), _rec(200)], "errored": [], "incomplete": []}
    result = evaluate(records, SLO, duration_s=2.0)
    assert result.attainment == 1.0
    assert result.goodput_rps == 1.0


def test_errored_requests_count_against_attainment():
    """A 429 is a failure to serve; hiding it would flatter the endpoint."""
    records = {"successful": [_rec(100)], "errored": [_rec(None)], "incomplete": []}
    result = evaluate(records, SLO, duration_s=1.0)
    assert result.considered == 2
    assert result.attainment == 0.5


def test_incomplete_requests_are_excluded():
    """Those were cut off by our own max_duration, not by the server."""
    records = {"successful": [_rec(100)], "errored": [], "incomplete": [_rec(100), _rec(100)]}
    result = evaluate(records, SLO, duration_s=1.0)
    assert result.considered == 1
    assert result.excluded_incomplete == 2
    assert result.attainment == 1.0


def test_a_single_breached_objective_fails_the_request():
    records = {"successful": [_rec(100, tpot=999)], "errored": [], "incomplete": []}
    result = evaluate(records, SLO, duration_s=1.0)
    assert result.attainment == 0.0
    assert result.per_objective["ttft_ms"] == 1.0
    assert result.per_objective["tpot_ms"] == 0.0


def test_missing_measurement_counts_as_a_miss():
    records = {"successful": [_rec(None)], "errored": [], "incomplete": []}
    assert evaluate(records, SLO, duration_s=1.0).attainment == 0.0


def test_no_objectives_yields_null_not_zero():
    records = {"successful": [_rec(100)], "errored": [], "incomplete": []}
    result = evaluate(records, None, duration_s=1.0)
    assert result.attainment is None
    assert result.goodput_rps is None


def test_definition_is_stated_in_the_output():
    records = {"successful": [_rec(100)], "errored": [], "incomplete": []}
    definition = evaluate(records, SLO, duration_s=1.0).definition
    assert "ttft_ms <= 300ms" in definition
    assert "errored" in definition
