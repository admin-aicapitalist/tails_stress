"""Compile a Scenario into GuideLLM invocations.

Everything that can go in the scenario *file* does, and only non-secret
switches go on argv. That is not a style choice: `guidellm run -c <file>`
accepts a full backend block including `api_key`, and a verified probe showed
the token then appears in zero process cmdlines, whereas `--backend
...,api_key=X` is world-readable through /proc. See notes/guidellm-0.7.3-probe.md.

Pure functions only — no file writes, no environment reads, no subprocess. The
runner owns all of that, which is what makes the argv shape testable by string
equality.
"""

import json
from dataclasses import dataclass, field
from pathlib import Path, PurePath
from typing import Any

from tail_stress.config import Scenario

REDACTED = "***REDACTED***"


@dataclass(frozen=True)
class Level:
    """One load level == one GuideLLM invocation when splitting."""

    index: int
    profile: dict[str, Any]
    label: str

    @property
    def dirname(self) -> str:
        return f"level-{self.index:03d}"


@dataclass(frozen=True)
class Invocation:
    """A single `guidellm run`, ready for the runner to execute."""

    level: Level
    argv: list[str]
    spec: dict[str, Any]
    spec_redacted: dict[str, Any]
    spec_path: PurePath
    out_dir: PurePath
    report_path: PurePath
    argv_redacted: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------
# spec fragments
# --------------------------------------------------------------------------


def backend_spec(scenario: Scenario, api_key: str | None) -> dict[str, Any]:
    t = scenario.target
    spec: dict[str, Any] = {
        "kind": t.kind,
        "target": t.base_url,
        "model": t.model,
        "request_format": t.request_format,
        "stream": t.stream,
        "verify": t.verify,
        "timeout": t.timeout_s,
    }
    if t.api_routes:
        spec["api_routes"] = t.api_routes
    if not t.validate_backend:
        spec["validate_backend"] = False
    extras: dict[str, Any] = {}
    if t.extras.body:
        extras["body"] = t.extras.body
    if t.extras.headers:
        extras["headers"] = t.extras.headers
    if t.extras.params:
        extras["params"] = t.extras.params
    if extras:
        spec["extras"] = extras
    if api_key:
        spec["api_key"] = api_key
    return spec


def data_spec(scenario: Scenario) -> list[dict[str, Any]]:
    d = scenario.workload.data
    spec: dict[str, Any] = {"kind": d.kind}
    if d.kind == "synthetic_text":
        spec["prompt_tokens"] = d.prompt_tokens
        spec["output_tokens"] = d.output_tokens
    if d.source:
        spec["source"] = d.source
    if d.path:
        spec["path"] = d.path
    return [spec]


def constraint_specs(scenario: Scenario) -> list[dict[str, Any]]:
    c = scenario.constraints
    out: list[dict[str, Any]] = []
    if c.max_duration_s is not None:
        out.append({"kind": "max_duration", "seconds": c.max_duration_s})
    if c.max_requests is not None:
        out.append({"kind": "max_requests", "count": c.max_requests})
    if c.max_errors is not None:
        out.append({"kind": "max_errors", "count": c.max_errors})
    if c.over_saturation:
        out.append({"kind": "over_saturation"})
    return out


def metrics_spec(scenario: Scenario) -> dict[str, Any] | None:
    """GuideLLM 0.7.3's generative metrics args accept no SLO block.

    The upstream SLO guide documents a main-branch feature that the released
    package rejects with "Extra inputs are not permitted at metrics.generative.slo".
    Objectives are therefore evaluated by tail_stress.slo against the retained
    per-request records, and nothing SLO-shaped is sent to GuideLLM.
    """
    return None


def output_specs(scenario: Scenario, out_dir: PurePath) -> list[dict[str, Any]]:
    """Always emit json first.

    Passing any --output replaces GuideLLM's default json+csv pair, and the
    analyzer reads the json — so it is never optional.
    """
    formats = ["json"] + [f for f in scenario.outputs.formats if f != "json"]
    ext = {"json": "json", "yaml": "yaml", "csv": "csv", "html": "html", "plot": "png"}
    return [{"kind": f, "path": str(out_dir / f"benchmarks.{ext[f]}")} for f in formats]


def expand_levels(scenario: Scenario) -> list[Level]:
    """Materialize the profile into one or more load levels.

    A list-valued `streams` or `rate` means several levels. Everything else is
    a single level, including `sweep` — GuideLLM expands that internally into
    its own sub-benchmarks, which the reader flattens afterwards.
    """
    p = scenario.load.profile
    if p.kind == "concurrent" and p.streams:
        return [
            Level(i, {"kind": "concurrent", "streams": n}, f"concurrent@{n}")
            for i, n in enumerate(p.streams)
        ]
    if p.kind in {"constant", "poisson"} and p.rate:
        return [
            Level(i, {"kind": p.kind, "rate": r}, f"{p.kind}@{r}")
            for i, r in enumerate(p.rate)
        ]

    spec: dict[str, Any] = {"kind": p.kind}
    if p.kind == "sweep":
        if p.sweep_size is not None:
            spec["sweep_size"] = p.sweep_size
        if p.rampup_duration is not None:
            spec["rampup_duration"] = p.rampup_duration
    if p.kind == "throughput" and p.max_concurrency is not None:
        spec["max_concurrency"] = p.max_concurrency
    return [Level(0, spec, p.kind)]


def build_spec(
    scenario: Scenario,
    level: Level,
    out_dir: PurePath,
    api_key: str | None,
) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "backend": backend_spec(scenario, api_key),
        "data": data_spec(scenario),
        "profile": level.profile,
        "outputs": output_specs(scenario, out_dir),
    }
    constraints = constraint_specs(scenario)
    if constraints:
        spec["constraints"] = constraints
    if scenario.workload.tokenizer is not None:
        spec["tokenizer"] = {
            "kind": scenario.workload.tokenizer.kind,
            "model": scenario.workload.tokenizer.model,
        }
    if scenario.workload.seed is not None:
        spec["seed"] = {"kind": "static", "value": scenario.workload.seed}
    metrics = metrics_spec(scenario)
    if metrics is not None:
        spec["metrics"] = metrics
    return spec


def redact_spec(spec: dict[str, Any]) -> dict[str, Any]:
    out = json.loads(json.dumps(spec))
    if "api_key" in out.get("backend", {}):
        out["backend"]["api_key"] = REDACTED
    headers = out.get("backend", {}).get("extras", {}).get("headers")
    if isinstance(headers, dict):
        for key in headers:
            if key.lower() in {"authorization", "x-api-key", "x-goog-api-key"}:
                headers[key] = REDACTED
    return out


def redact_argv(argv: list[str], secrets: set[str]) -> list[str]:
    """Defence in depth. Nothing should reach argv, but if it does, mask it."""
    out = []
    for arg in argv:
        for secret in secrets:
            if secret and secret in arg:
                arg = arg.replace(secret, REDACTED)
        out.append(arg)
    return out


def combined_level(scenario: Scenario, levels: list[Level]) -> tuple[Level, tuple[str, str] | None]:
    """Fold several levels into one invocation using GuideLLM's --override.

    `--override profile.streams 1,2,4,8` runs every level inside one process,
    which keeps GuideLLM's own sub-benchmark bookkeeping intact. It does not
    help with credential lifetime — that is what splitting is for — but when
    the token comfortably outlives the run it is the cheaper path.
    """
    p = scenario.load.profile
    if len(levels) <= 1:
        return levels[0], None
    if p.kind == "concurrent" and p.streams:
        values = ",".join(str(v) for v in p.streams)
        return Level(0, {"kind": "concurrent"}, f"concurrent@[{values}]"), ("profile.streams", values)
    if p.kind in {"constant", "poisson"} and p.rate:
        values = ",".join(str(v) for v in p.rate)
        return Level(0, {"kind": p.kind}, f"{p.kind}@[{values}]"), ("profile.rate", values)
    return levels[0], None


def build_invocation(
    scenario: Scenario,
    level: Level,
    run_dir: Path,
    *,
    api_key: str | None,
    guidellm_bin: str = "guidellm",
    multi_level: bool,
    override: tuple[str, str] | None = None,
) -> Invocation:
    out_dir = run_dir / "guidellm" / level.dirname if multi_level else run_dir / "guidellm"
    spec_path = run_dir / ".secret" / f"{level.dirname}.spec.json"

    spec = build_spec(scenario, level, out_dir, api_key)
    argv = [
        guidellm_bin,
        "run",
        "-c",
        str(spec_path),
        "--label",
        f"tail_stress_run={run_dir.name}",
        "--label",
        f"level={level.index}",
        "--label",
        f"scenario={scenario.name}",
        "--disable-console-interactive",
    ]
    if override is not None:
        argv += ["--override", override[0], override[1]]
    argv += list(scenario.runtime.extra_args)
    secrets = {api_key} if api_key else set()
    return Invocation(
        level=level,
        argv=argv,
        spec=spec,
        spec_redacted=redact_spec(spec),
        spec_path=spec_path,
        out_dir=out_dir,
        report_path=out_dir / "benchmarks.json",
        argv_redacted=redact_argv(argv, secrets),
    )
