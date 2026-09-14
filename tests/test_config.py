import pytest

from tail_stress.config import ConfigError, expand_env, load_scenario

SCENARIOS = ["mock-local.yaml", "vllm-local.yaml"]


def _write(tmp_path, text):
    path = tmp_path / "s.yaml"
    path.write_text(text)
    return path


MINIMAL = """
name: t
target:
  base_url: http://x
  model: m
constraints:
  max_duration_s: 5
"""


@pytest.mark.parametrize("name", SCENARIOS)
def test_shipped_scenarios_load(repo_scenario, name):
    scenario = load_scenario(repo_scenario(name))
    assert scenario.name
    assert scenario.target.base_url


def test_gemma_scenario_needs_project_env(repo_scenario):
    with pytest.raises(ConfigError, match=r"GCP_PROJECT_ID"):
        load_scenario(repo_scenario("gemma4-maas.yaml"), env={})


def test_gemma_scenario_expands_project(repo_scenario):
    scenario = load_scenario(repo_scenario("gemma4-maas.yaml"), env={"GCP_PROJECT_ID": "proj-1"})
    assert "projects/proj-1/locations/global" in scenario.target.base_url
    # The base URL already ends in /endpoints/openapi and Vertex 404s on a
    # repeated /v1, so the enum value is remapped onto the real path.
    assert scenario.target.request_format == "/v1/chat/completions"
    assert scenario.target.api_routes["/v1/chat/completions"] == "chat/completions"


def test_invalid_request_format_is_rejected_with_the_workaround(tmp_path):
    path = tmp_path / "s.yaml"
    path.write_text("name: t\ntarget:\n  base_url: http://x\n  model: m\n"
                    "  request_format: /chat/completions\nconstraints:\n  max_duration_s: 5\n")
    with pytest.raises(ConfigError, match="remap it with target.api_routes"):
        load_scenario(path)


def test_unknown_key_is_rejected_by_path(tmp_path):
    path = _write(tmp_path, MINIMAL + "\nworkload:\n  dataa: {}\n")
    with pytest.raises(ConfigError, match=r"workload: unknown key\(s\) dataa"):
        load_scenario(path)


def test_missing_stopping_condition_is_rejected(tmp_path):
    path = _write(tmp_path, "name: t\ntarget: {base_url: 'http://x', model: m}\nconstraints:\n  max_duration_s: null\n")
    with pytest.raises(ConfigError, match="stopping condition"):
        load_scenario(path)


def test_ttft_slo_without_streaming_is_rejected(tmp_path):
    path = _write(tmp_path, MINIMAL + "\ntarget:\n  base_url: http://x\n  model: m\n  stream: false\nslo:\n  ttft_ms: 100\n")
    with pytest.raises(ConfigError, match="undefined without streaming"):
        load_scenario(path)


def test_concurrent_profile_requires_streams(tmp_path):
    path = _write(tmp_path, MINIMAL + "\nload:\n  profile:\n    kind: concurrent\n")
    with pytest.raises(ConfigError, match="'streams' is empty"):
        load_scenario(path)


def test_optional_nested_dataclass_is_built():
    """Regression: `Tokenizer | None` is a UnionType with no __name__."""
    scenario = load_scenario.__module__  # noqa: F841
    from tail_stress.config import Workload, _build

    built = _build(Workload, {"tokenizer": {"kind": "huggingface_auto", "model": "gpt2"}}, "workload")
    assert built.tokenizer.model == "gpt2"


def test_expand_env_reports_missing_variable():
    with pytest.raises(ConfigError, match=r"a\.b: environment variable \$\{NOPE\}"):
        expand_env({"a": {"b": "${NOPE}"}}, env={})
