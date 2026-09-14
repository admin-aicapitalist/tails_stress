import json
from pathlib import Path

from tail_stress.config import load_scenario
from tail_stress.flags import (
    REDACTED,
    build_invocation,
    build_spec,
    combined_level,
    expand_levels,
    redact_argv,
    redact_spec,
)

SECRET = "ya29.SENTINEL_TOKEN"


def _scenario(repo_scenario):
    return load_scenario(repo_scenario("mock-local.yaml"))


def test_levels_expand_from_streams(repo_scenario):
    levels = expand_levels(_scenario(repo_scenario))
    assert [lvl.profile["streams"] for lvl in levels] == [1, 2, 4, 8]
    assert [lvl.dirname for lvl in levels] == ["level-000", "level-001", "level-002", "level-003"]


def test_sweep_is_a_single_level(repo_scenario):
    levels = expand_levels(load_scenario(repo_scenario("vllm-local.yaml")))
    assert len(levels) == 1
    assert levels[0].profile == {"kind": "sweep", "sweep_size": 8, "rampup_duration": 10}


def test_combined_level_uses_override(repo_scenario):
    scenario = _scenario(repo_scenario)
    merged, override = combined_level(scenario, expand_levels(scenario))
    assert merged.profile == {"kind": "concurrent"}
    assert override == ("profile.streams", "1,2,4,8")


def test_json_output_is_always_first(repo_scenario):
    scenario = _scenario(repo_scenario)
    spec = build_spec(scenario, expand_levels(scenario)[0], Path("/out"), None)
    kinds = [o["kind"] for o in spec["outputs"]]
    # Passing any --output replaces GuideLLM's default json+csv pair, and the
    # analyzer reads the json, so it must never be dropped.
    assert kinds[0] == "json"
    assert spec["outputs"][0]["path"] == "/out/benchmarks.json"


def test_no_slo_is_sent_to_guidellm(repo_scenario):
    """0.7.3 rejects metrics.generative.slo; objectives are ours to evaluate."""
    scenario = _scenario(repo_scenario)
    spec = build_spec(scenario, expand_levels(scenario)[0], Path("/out"), None)
    assert "metrics" not in spec
    assert scenario.slo is not None and scenario.slo.ttft_ms == 300


def test_constraints_become_a_list(repo_scenario):
    scenario = _scenario(repo_scenario)
    spec = build_spec(scenario, expand_levels(scenario)[0], Path("/out"), None)
    assert spec["constraints"] == [{"kind": "max_duration", "seconds": 10}]


def test_secret_reaches_the_spec_but_never_argv(repo_scenario, tmp_path):
    scenario = _scenario(repo_scenario)
    inv = build_invocation(
        scenario, expand_levels(scenario)[0], tmp_path / "run",
        api_key=SECRET, guidellm_bin="guidellm", multi_level=True,
    )
    assert inv.spec["backend"]["api_key"] == SECRET
    joined = " ".join(inv.argv)
    assert SECRET not in joined
    assert "-c" in inv.argv
    assert str(inv.spec_path) in inv.argv


def test_redaction_covers_spec_and_argv():
    spec = {"backend": {"api_key": SECRET, "extras": {"headers": {"Authorization": f"Bearer {SECRET}"}}}}
    red = redact_spec(spec)
    assert SECRET not in json.dumps(red)
    assert red["backend"]["api_key"] == REDACTED
    assert redact_argv([f"--x={SECRET}"], {SECRET}) == [f"--x={REDACTED}"]


def test_redact_spec_does_not_mutate_input():
    spec = {"backend": {"api_key": SECRET}}
    redact_spec(spec)
    assert spec["backend"]["api_key"] == SECRET
