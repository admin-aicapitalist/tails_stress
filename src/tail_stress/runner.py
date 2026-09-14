"""Execute a scenario: preflight, spawn GuideLLM, keep the evidence.

The secret handling here is the part worth reading. The resolved spec —
api_key included — goes into a 0600 file created with O_EXCL inside a 0700
directory, and only its path reaches argv. A probe against the mock server
confirmed the token then appears in zero process cmdlines. The file is removed
in a finally block; what stays on disk is the redacted copy.
"""

import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tail_stress import analyze, duration, provenance
from tail_stress.auth import Token, TokenProvider, build_provider
from tail_stress.config import Scenario, to_dict
from tail_stress.flags import Invocation, Level, build_invocation, combined_level, expand_levels


class RunError(RuntimeError):
    pass


@dataclass
class RunResult:
    run_dir: Path
    exit_codes: list[int]
    summary_path: Path | None
    state: str  # completed | partial | failed


def make_run_id(scenario: Scenario, repo_root: Path) -> str:
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    sha = (provenance.git_info(repo_root).get("short_sha") or "nogit")[:7]
    return f"{stamp}__{scenario.name}__{sha}"


def should_split(scenario: Scenario, levels: list[Level], token: Token | None) -> bool:
    """Decide whether each level gets its own process.

    Splitting costs nothing but startup time and buys a fresh token per level,
    which is the only way a long run survives a 1-hour credential. It is only
    possible when the profile already names discrete levels — a sweep computes
    its own rates internally, so there is nothing to split on.
    """
    mode = scenario.load.split
    if mode == "always":
        return len(levels) > 1
    if mode == "never":
        return False
    if len(levels) <= 1:
        return False
    if token is None or token.remaining_s() == float("inf"):
        return False
    est = duration.estimate(scenario, levels)
    return est.total_s > 0.5 * token.remaining_s()


def _write_secret_spec(path: Path, spec: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    if path.exists():
        path.unlink()
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump({"spec": spec}, fh, indent=2)


def _execute(inv: Invocation, run_dir: Path, timeout_s: float) -> int:
    log_dir = run_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"{inv.level.dirname}.log"
    inv.out_dir.mkdir(parents=True, exist_ok=True)

    _write_secret_spec(Path(inv.spec_path), inv.spec)
    try:
        with open(log_path, "w") as log:
            log.write(f"$ {' '.join(inv.argv_redacted)}\n\n")
            log.flush()
            proc = subprocess.Popen(inv.argv, stdout=log, stderr=subprocess.STDOUT)
            try:
                return proc.wait(timeout=timeout_s)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=30)
                log.write(f"\n[tail_stress] killed after {timeout_s:.0f}s wall-clock timeout\n")
                return 124
    finally:
        Path(inv.spec_path).unlink(missing_ok=True)


def run_scenario(
    scenario: Scenario,
    *,
    results_root: Path,
    repo_root: Path,
    provider: TokenProvider | None = None,
    dry_run: bool = False,
    allow_token_overrun: bool = False,
) -> RunResult:
    provider = provider or build_provider(scenario.auth)
    levels = expand_levels(scenario)
    est = duration.estimate(scenario, levels)
    duration.check_cost_budget(est, scenario)

    # Minted as late as possible: every second spent on setup is a second of
    # token lifetime the run does not get back.
    token = provider.token(force_refresh=True)
    split = should_split(scenario, levels, token)
    duration.check_token_budget(est, token, split=split, allow_overrun=allow_token_overrun)

    guidellm_bin = scenario.runtime.guidellm_bin or shutil.which("guidellm")
    if guidellm_bin is None:
        raise RunError(
            "guidellm is not on PATH. Install the benchmarking extra:\n"
            "  uv sync --group bench"
        )

    run_id = make_run_id(scenario, repo_root)
    run_dir = results_root / run_id
    api_key = token.value if token else None

    if split:
        invocations = [
            build_invocation(
                scenario, level, run_dir, api_key=api_key,
                guidellm_bin=guidellm_bin, multi_level=True,
            )
            for level in levels
        ]
    else:
        merged, override = combined_level(scenario, levels)
        invocations = [
            build_invocation(
                scenario, merged, run_dir, api_key=api_key,
                guidellm_bin=guidellm_bin, multi_level=False, override=override,
            )
        ]

    est_dict = {
        "per_level_s": est.per_level_s,
        "total_s": est.total_s,
        "levels": est.levels,
        "split": split,
        "prompt_tokens": est.prompt_tokens,
        "output_tokens": est.output_tokens,
        "total_tokens": est.total_tokens,
    }

    if dry_run:
        print(f"run_id:      {run_id}")
        print(f"levels:      {est.levels} ({'split into separate processes' if split else 'single process'})")
        print(f"projected:   {est.total_s:.0f}s total, {est.per_level_s:.0f}s per level")
        print(f"est. tokens: {est.total_tokens:,} ({est.prompt_tokens:,} prompt + {est.output_tokens:,} output)")
        if token:
            print(f"token:       {token.remaining_s():.0f}s remaining ({token.expiry_source} expiry)")
        for inv in invocations:
            print(f"\n[{inv.level.label}]")
            print("  $ " + " ".join(inv.argv_redacted))
            print("  spec: " + json.dumps(inv.spec_redacted, indent=2).replace("\n", "\n        "))
        return RunResult(run_dir=run_dir, exit_codes=[], summary_path=None, state="dry-run")

    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "scenario.resolved.json").write_text(
        json.dumps(to_dict(scenario), indent=2, sort_keys=True) + "\n"
    )
    prov = provenance.collect(
        run_id=run_id,
        scenario=scenario,
        target={
            "kind": scenario.target.kind,
            "base_url": scenario.target.base_url,
            "model": scenario.target.model,
            "request_format": scenario.target.request_format,
            "stream": scenario.target.stream,
        },
        auth={**provider.describe(), **(token.describe() if token else {})},
        estimate=est_dict,
        secret_mode="scenario_file",
        repo_root=repo_root,
    )
    provenance.write(run_dir / "provenance.json", prov)

    exit_codes: list[int] = []
    # Generous: the estimate is a projection, and killing a nearly-finished
    # benchmark loses the whole level.
    timeout_s = max(est.per_level_s * 3 + 300, 600)
    for inv in invocations:
        if split:
            token = provider.token(force_refresh=True)
            inv = build_invocation(
                scenario, inv.level, run_dir,
                api_key=token.value if token else None,
                guidellm_bin=guidellm_bin, multi_level=True,
            )
        print(f"[tail_stress] level {inv.level.index} ({inv.level.label}) ...", flush=True)
        code = _execute(inv, run_dir, timeout_s)
        exit_codes.append(code)
        print(f"[tail_stress] level {inv.level.index} exit={code}", flush=True)

    prov["finished_utc"] = provenance.utc_now()
    prov["exit_codes"] = exit_codes
    provenance.write(run_dir / "provenance.json", prov)

    # A partial run is still data. Summarize whatever landed.
    summary_path = None
    state = "completed" if all(c == 0 for c in exit_codes) else "partial"
    try:
        summary_path = analyze.write_summary(run_dir)
    except FileNotFoundError:
        state = "failed"
    (run_dir / "status.json").write_text(
        json.dumps({"state": state, "exit_codes": exit_codes}, indent=2) + "\n"
    )
    return RunResult(run_dir=run_dir, exit_codes=exit_codes, summary_path=summary_path, state=state)
