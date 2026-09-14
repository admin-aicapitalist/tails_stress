import pytest

from tail_stress.auth import Token
from tail_stress.config import load_scenario
from tail_stress.duration import CostBudgetError, TokenBudgetError, check_cost_budget, check_token_budget, estimate
from tail_stress.flags import expand_levels


def _token(remaining):
    import time
    return Token("t", time.time() + remaining, "gcloud", "probed")


def _est(repo_scenario, name="mock-local.yaml", env=None):
    s = load_scenario(repo_scenario(name), env=env)
    return s, estimate(s, expand_levels(s))


def test_estimate_scales_with_levels(repo_scenario):
    _, est = _est(repo_scenario)
    assert est.levels == 4
    assert est.total_s > est.per_level_s * 4


def test_sweep_accounts_for_its_sub_benchmarks(repo_scenario):
    """A sweep is synchronous + throughput + sweep_size rates in one process."""
    _, est = _est(repo_scenario, "vllm-local.yaml")
    assert est.levels == 1
    assert est.per_level_s > 60 * 8


def test_token_budget_passes_with_headroom(repo_scenario):
    _, est = _est(repo_scenario)
    check_token_budget(est, _token(10_000), split=False)


def test_token_budget_refuses_a_run_that_outlives_its_credential(repo_scenario):
    _, est = _est(repo_scenario)
    with pytest.raises(TokenBudgetError) as exc:
        check_token_budget(est, _token(30), split=False)
    message = str(exc.value)
    assert "guidellm#1104" in message
    assert "load.split: always" in message


def test_splitting_only_needs_one_level_to_fit(repo_scenario):
    """The whole point of splitting: each process gets a fresh token."""
    _, est = _est(repo_scenario)
    with pytest.raises(TokenBudgetError):
        check_token_budget(est, _token(60), split=False)
    check_token_budget(est, _token(60), split=True)


def test_overrun_can_be_forced(repo_scenario):
    _, est = _est(repo_scenario)
    check_token_budget(est, _token(1), split=False, allow_overrun=True)


def test_no_token_means_no_lifetime_limit(repo_scenario):
    _, est = _est(repo_scenario)
    check_token_budget(est, None, split=False)


def test_cost_budget_refuses_an_oversized_sweep(repo_scenario):
    scenario, est = _est(repo_scenario, "gemma4-maas.yaml", env={"GCP_PROJECT_ID": "p"})
    check_cost_budget(est, scenario)
    from dataclasses import replace
    tiny = replace(scenario, budget=replace(scenario.budget, max_total_tokens=10))
    with pytest.raises(CostBudgetError, match="bills per token"):
        check_cost_budget(est, tiny)
