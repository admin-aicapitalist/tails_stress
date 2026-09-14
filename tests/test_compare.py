import json

from tail_stress.compare import compare, compatibility_warnings, format_table


def _summary(run_id, model="m", rates=(1.0, 2.0), ttft=(100.0, 200.0), prompt_tokens=256):
    return {
        "run_id": run_id,
        "label": run_id,
        "target": {"model": model},
        "workload": {"data": {"prompt_tokens": prompt_tokens, "output_tokens": 64}},
        "slo": {"ttft_ms": 300, "attainment_target": 0.99},
        "derived": {"max_rate_meeting_slo": {"value": max(rates)}, "knee": {"value": None}},
        "levels": [
            {"index": i, "achieved": {"request_rate_mean": r},
             "metrics": {"ttft_ms": {"p99": t}},
             "slo": {"attainment": 1.0, "goodput_rps": r}, "error_rate": 0.0}
            for i, (r, t) in enumerate(zip(rates, ttft))
        ],
    }


def _write(tmp_path, summary):
    d = tmp_path / summary["run_id"]
    d.mkdir()
    (d / "summary.json").write_text(json.dumps(summary))
    return d


def test_identical_runs_have_no_warnings():
    assert compatibility_warnings([_summary("a"), _summary("b")]) == []


def test_different_models_are_flagged():
    warnings = compatibility_warnings([_summary("a", model="x"), _summary("b", model="y")])
    assert any("target.model" in w for w in warnings)


def test_different_workloads_are_flagged():
    """Two runs at different prompt sizes would otherwise tabulate cleanly."""
    warnings = compatibility_warnings([_summary("a"), _summary("b", prompt_tokens=1024)])
    assert any("workload.data" in w for w in warnings)


def test_rows_align_on_matching_rates(tmp_path):
    a = _write(tmp_path, _summary("a"))
    b = _write(tmp_path, _summary("b", ttft=(150.0, 400.0)))
    result = compare([a, b])
    assert len(result["rows"]) == 2
    first = result["rows"][0]["by_run"]
    assert first["a"]["ttft_ms.p99"] == 100.0
    assert first["b"]["ttft_ms.p99"] == 150.0
    assert all(v["aligned"] == "exact" for v in first.values())


def test_nearest_alignment_is_marked_approximate(tmp_path):
    a = _write(tmp_path, _summary("a", rates=(1.0, 2.0)))
    b = _write(tmp_path, _summary("b", rates=(1.5, 2.6)))
    result = compare([a, b])
    assert any("nearest achieved rate" in w for w in result["warnings"])


def test_table_renders_warnings_first(tmp_path):
    a = _write(tmp_path, _summary("a", model="x"))
    b = _write(tmp_path, _summary("b", model="y"))
    text = format_table(compare([a, b]))
    assert text.splitlines()[0].strip().startswith("!")
    assert "ttft_ms.p99" in text
