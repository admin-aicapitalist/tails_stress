import json
import shutil

import pytest

from tail_stress.analyze import SCHEMA_VERSION, summarize
from tail_stress.reader import PERCENTILES


@pytest.fixture
def run_dir(tmp_path, mock_report_path):
    """A results directory shaped like a real single-process run."""
    gdir = tmp_path / "guidellm"
    gdir.mkdir(parents=True)
    shutil.copyfile(mock_report_path, gdir / "benchmarks.json")
    (tmp_path / "scenario.resolved.json").write_text(json.dumps({
        "name": "mock-local",
        "label": "Mock",
        "target": {"kind": "openai_http", "base_url": "http://x", "model": "mock-gemma",
                   "request_format": "/v1/chat/completions", "stream": True},
        "workload": {"data": {"kind": "synthetic_text", "prompt_tokens": 256, "output_tokens": 64}},
        "slo": {"ttft_ms": 300, "tpot_ms": 40, "e2el_ms": 20000, "attainment_target": 0.99},
    }))
    (tmp_path / "provenance.json").write_text(json.dumps({
        "created_utc": "2026-09-14T19:00:00Z", "guidellm": {"version": "0.7.3"},
    }))
    return tmp_path


def test_schema_and_level_count(run_dir):
    s = summarize(run_dir)
    assert s["schema_version"] == SCHEMA_VERSION
    assert len(s["levels"]) == 4


def test_levels_are_ordered_by_offered_load(run_dir):
    s = summarize(run_dir)
    conc = [lvl["requested_concurrency"] for lvl in s["levels"]]
    assert conc == sorted(conc)
    assert [lvl["index"] for lvl in s["levels"]] == [0, 1, 2, 3]


def test_every_metric_has_every_percentile(run_dir):
    for level in summarize(run_dir)["levels"]:
        for name in ("ttft_ms", "itl_ms", "tpot_ms", "e2e_ms"):
            assert set(PERCENTILES).issubset(level["metrics"][name])


def test_slo_is_computed_and_defined(run_dir):
    level = summarize(run_dir)["levels"][0]
    assert level["slo"]["attainment"] == pytest.approx(1.0)
    assert level["slo"]["goodput_rps"] > 0
    assert "ttft_ms <= 300ms" in level["slo"]["definition"]


def test_caveats_travel_with_the_data(run_dir):
    notes = " ".join(summarize(run_dir)["notes"])
    assert "guidellm#1145" in notes          # ITL is a per-request average
    assert "computed by tail_stress" in notes  # SLO is ours, not GuideLLM's


def test_derived_block_is_populated(run_dir):
    derived = summarize(run_dir)["derived"]
    assert derived["max_rate_meeting_slo"]["value"] is not None
    assert derived["tail_amplification"]["p99_over_p50"] is not None
    assert "method" in derived["knee"]


def test_missing_report_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        summarize(tmp_path)


def test_split_run_reports_are_merged(tmp_path, mock_report_path):
    """Split runs write one report per level; the summary must not show the seam."""
    for i in range(2):
        d = tmp_path / "guidellm" / f"level-{i:03d}"
        d.mkdir(parents=True)
        shutil.copyfile(mock_report_path, d / "benchmarks.json")
    s = summarize(tmp_path)
    assert len(s["levels"]) == 8
    assert len(s["source"]["reports"]) == 2
