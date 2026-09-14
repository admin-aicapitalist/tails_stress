from tail_stress.derive import knee, max_rate_meeting_slo, saturation_detected, tail_amplification


def _level(i, rate, ttft_p99, attainment=1.0, p50=None, error_rate=0.0):
    return {
        "index": i,
        "achieved": {"request_rate_mean": rate},
        "metrics": {"ttft_ms": {"p50": p50 if p50 is not None else ttft_p99, "p99": ttft_p99}},
        "slo": {"attainment": attainment, "goodput_rps": rate * attainment},
        "error_rate": error_rate,
    }


def test_knee_found_on_a_hockey_stick():
    levels = [_level(0, 1, 100), _level(1, 2, 110), _level(2, 4, 130), _level(3, 8, 900)]
    result = knee(levels)
    assert result["value"] == 4
    assert result["baseline"] == 100


def test_no_knee_when_the_curve_stays_flat():
    """Reporting the top rate as 'the knee' would invent one."""
    levels = [_level(0, 1, 100), _level(1, 2, 105), _level(2, 4, 110)]
    result = knee(levels)
    assert result["value"] is None
    assert "no knee within the tested range" in result["method"]


def test_knee_needs_enough_levels():
    assert knee([_level(0, 1, 100), _level(1, 2, 400)])["value"] is None


def test_max_rate_scans_from_the_top():
    """One noisy dip at low load must not truncate the answer."""
    levels = [_level(0, 1, 100, attainment=0.80), _level(1, 2, 100, attainment=1.0)]
    result = max_rate_meeting_slo(levels, 0.99)
    assert result["value"] == 2


def test_max_rate_is_null_when_nothing_qualifies():
    levels = [_level(0, 1, 100, attainment=0.5)]
    assert max_rate_meeting_slo(levels, 0.99)["value"] is None


def test_saturation_from_throughput_regression():
    levels = [_level(0, 1, 100), _level(1, 4, 100), _level(2, 2, 100)]
    assert saturation_detected(levels)["throughput_regressed"] is True


def test_saturation_from_errors_alone():
    """A throttled endpoint saturates on errors without throughput regressing."""
    levels = [_level(0, 1, 100, error_rate=0.5), _level(1, 2, 100, error_rate=0.5)]
    result = saturation_detected(levels)
    assert result["value"] is True
    assert result["throughput_regressed"] is False
    assert result["error_rate_above_1pct"] is True


def test_tail_amplification_uses_the_lowest_load_level():
    levels = [_level(0, 1, 200, p50=100), _level(1, 8, 900, p50=100)]
    assert tail_amplification(levels)["p99_over_p50"] == 2.0
