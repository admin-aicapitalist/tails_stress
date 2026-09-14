"""How long will this run take, how many tokens will it burn, and does the
token outlive it?

All three questions are answered before a single request is sent. On a metered
endpoint the token estimate is the difference between a cheap experiment and a
surprising bill; on a Google endpoint the lifetime check is the difference
between a clean refusal and a sweep that 401s at level 7 of 10.
"""

from dataclasses import dataclass

from tail_stress.auth import Token
from tail_stress.config import Scenario
from tail_stress.flags import Level


class TokenBudgetError(RuntimeError):
    """The run cannot finish inside the token's remaining lifetime."""


class CostBudgetError(RuntimeError):
    """The run would exceed budget.max_total_tokens."""


@dataclass(frozen=True)
class Estimate:
    per_level_s: float
    total_s: float
    levels: int
    prompt_tokens: int
    output_tokens: int

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.output_tokens


def estimate(scenario: Scenario, levels: list[Level]) -> Estimate:
    c = scenario.constraints
    rt = scenario.runtime

    # A level runs until whichever constraint trips first. max_duration is the
    # only one we can bound without knowing the achieved rate, so a
    # requests-only run is estimated optimistically and flagged by the caller.
    level_s = float(c.max_duration_s) if c.max_duration_s is not None else 0.0
    level_s += rt.per_level_overhead_s

    n = len(levels)
    p = scenario.load.profile
    if p.kind == "sweep":
        # GuideLLM's sweep is synchronous + throughput + sweep_size interpolated
        # rates, all inside one process.
        sub = (p.sweep_size or 10) + 2
        level_s = level_s * sub + (p.rampup_duration or 0)

    total_s = level_s * n + rt.startup_overhead_s

    # Token estimate assumes each level saturates its duration at the observed
    # rate we cannot know yet, so use concurrency as the proxy for in-flight
    # requests and a conservative 1 request per second per stream.
    d = scenario.workload.data
    est_requests = 0
    for lvl in levels:
        streams = lvl.profile.get("streams") or lvl.profile.get("rate") or 1
        try:
            per_s = float(streams)
        except (TypeError, ValueError):
            per_s = 1.0
        window = float(c.max_duration_s or 0)
        est_requests += int(per_s * window)
    if c.max_requests is not None:
        est_requests = min(est_requests, c.max_requests * len(levels)) if est_requests else c.max_requests * len(levels)

    return Estimate(
        per_level_s=level_s,
        total_s=total_s,
        levels=n,
        prompt_tokens=est_requests * d.prompt_tokens,
        output_tokens=est_requests * d.output_tokens,
    )


def check_token_budget(
    est: Estimate,
    token: Token | None,
    *,
    split: bool,
    allow_overrun: bool = False,
) -> None:
    """Refuse a run that cannot finish on the token it will be given.

    When splitting, each level is its own process with its own fresh token, so
    only one level has to fit. That is the whole point of splitting.
    """
    if token is None or allow_overrun:
        return
    remaining = token.remaining_s()
    if remaining == float("inf"):
        return

    need = est.per_level_s if split else est.total_s
    if need <= 0.9 * remaining:
        return

    scope = "each level" if split else "the whole run"
    raise TokenBudgetError(
        f"Projected duration for {scope} is {need:.0f}s, but the token has "
        f"{remaining:.0f}s left ({token.expiry_source} expiry).\n"
        "GuideLLM reads api_key once at process start and cannot refresh it "
        "(guidellm#1104), so this run would fail partway with 401s.\n"
        "Fix by one of:\n"
        "  - re-authenticate now:   gcloud auth login\n"
        "  - split the run:         load.split: always\n"
        "  - shorten each level:    constraints.max_duration_s\n"
        "  - fewer levels:          load.profile.sweep_size / streams\n"
        "  - override (unwise):     --allow-token-overrun"
    )


def check_cost_budget(est: Estimate, scenario: Scenario) -> None:
    cap = scenario.budget.max_total_tokens
    if cap is None or est.total_tokens <= cap:
        return
    raise CostBudgetError(
        f"Projected {est.total_tokens:,} tokens "
        f"({est.prompt_tokens:,} prompt + {est.output_tokens:,} output) exceeds "
        f"budget.max_total_tokens = {cap:,}.\n"
        "This endpoint bills per token. Lower constraints.max_duration_s, use "
        "fewer levels, or raise the budget deliberately."
    )
