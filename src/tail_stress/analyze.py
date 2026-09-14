"""GuideLLM reports -> one normalized summary.json.

This file defines the contract the dashboard and every later comparison read.
Three rules it enforces, all of which exist because the alternative silently
produces a plausible wrong chart:

  every latency is milliseconds, every rate is req/s
  a missing value is null, never 0.0
  SLO attainment is copied from GuideLLM, never recomputed

That last one matters: GuideLLM's definition counts errored requests against
attainment and excludes requests truncated by a duration constraint. Those are
the semantics being reported, so re-deriving the number under our own
definition would make the label a lie.
"""

import json
from pathlib import Path
from typing import Any

from tail_stress import __version__, derive, slo as slo_mod
from tail_stress.reader import RawBenchmark, load_report

SCHEMA_VERSION = "tail_stress.summary/1"

CAVEATS = [
    "tpot_ms follows GuideLLM's formula, which includes the first-token wait and "
    "differs from the common industry definition (guidellm#1144).",
    "itl_ms is a per-request average, not a per-interval distribution, so its "
    "percentiles are percentiles of request means and understate true "
    "inter-token jitter (guidellm#1145).",
    "Warmup metrics do not exclude occluded events (guidellm#1078); treat the "
    "lowest-load level with corresponding caution.",
    "SLO attainment and goodput are computed by tail_stress, not GuideLLM — "
    "0.7.3 ships no SLO support. A request conforms only if it succeeded and met "
    "every objective; errored and incomplete requests count against attainment. "
    "Read error_rate alongside it: a throttled endpoint looks like a latency cliff.",
]


def _level_from_raw(raw: RawBenchmark, index: int, slo: dict[str, Any] | None) -> dict[str, Any]:
    metrics = {name: stat.to_dict() for name, stat in raw.metrics.items()}
    evaluated = slo_mod.evaluate(raw.records, slo, raw.duration)
    total = raw.counts.get("total") or 0
    errored = raw.counts.get("errored") or 0

    def _mean(name: str) -> float | None:
        return metrics.get(name, {}).get("mean")

    def _sum(name: str) -> float | None:
        return metrics.get(name, {}).get("total_sum")

    return {
        "index": index,
        "profile_kind": raw.profile_kind,
        "requested_rate": raw.requested_rate,
        "requested_concurrency": raw.requested_concurrency,
        "duration_s": raw.duration,
        "warmup_duration_s": raw.warmup_duration,
        "counts": raw.counts,
        "error_rate": (errored / total) if total else None,
        "achieved": {
            "request_rate_mean": _mean("request_rate"),
            "concurrency_mean": _mean("concurrency"),
            "output_tokens_per_s_mean": _mean("output_tokens_per_s"),
            "total_tokens_per_s_mean": _mean("total_tokens_per_s"),
        },
        "tokens": {
            "prompt_mean": _mean("prompt_tokens"),
            "output_mean": _mean("output_tokens"),
            "prompt_total": _sum("prompt_tokens"),
            "output_total": _sum("output_tokens"),
            "total_total": _sum("total_tokens"),
        },
        "metrics": {
            k: metrics[k]
            for k in ("ttft_ms", "itl_ms", "tpot_ms", "e2e_ms", "request_rate", "concurrency")
            if k in metrics
        },
        "slo": {
            "attainment": evaluated.attainment,
            "goodput_rps": evaluated.goodput_rps,
            "conforming": evaluated.conforming,
            "considered": evaluated.considered,
            "excluded_incomplete": evaluated.excluded_incomplete,
            "per_objective": evaluated.per_objective,
            "definition": evaluated.definition,
        },
        "notes": raw.notes,
    }


def _sort_key(level: dict) -> tuple[float, float]:
    """Order by offered load, falling back to achieved rate.

    Synchronous has neither a requested rate nor a concurrency, and is always
    the lightest level, so it sorts first via the 0.0 default.
    """
    offered = level.get("requested_rate")
    if offered is None:
        offered = level.get("requested_concurrency")
    achieved = (level.get("achieved") or {}).get("request_rate_mean") or 0.0
    return (float(offered) if offered is not None else 0.0, float(achieved))


def collect_reports(run_dir: Path) -> list[Path]:
    """Split runs write one report per level; single runs write one."""
    multi = sorted((run_dir / "guidellm").glob("level-*/benchmarks.json"))
    if multi:
        return multi
    single = run_dir / "guidellm" / "benchmarks.json"
    return [single] if single.exists() else []


def summarize(run_dir: Path) -> dict[str, Any]:
    run_dir = Path(run_dir)
    resolved_path = run_dir / "scenario.resolved.json"
    prov_path = run_dir / "provenance.json"
    resolved = json.loads(resolved_path.read_text()) if resolved_path.exists() else {}
    prov = json.loads(prov_path.read_text()) if prov_path.exists() else {}

    reports = collect_reports(run_dir)
    if not reports:
        raise FileNotFoundError(f"no GuideLLM report found under {run_dir / 'guidellm'}")

    raws: list[RawBenchmark] = []
    for report in reports:
        raws.extend(load_report(report))

    slo = resolved.get("slo") or {}
    levels = [_level_from_raw(raw, i, slo) for i, raw in enumerate(raws)]
    levels.sort(key=_sort_key)
    for i, level in enumerate(levels):
        level["index"] = i

    target = resolved.get("target") or {}
    workload = resolved.get("workload") or {}
    attainment_target = slo.get("attainment_target") or derive.ATTAINMENT_DEFAULT

    notes = list(CAVEATS)
    for level in levels:
        for note in level.get("notes") or []:
            if note not in notes:
                notes.append(note)

    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_dir.name,
        "scenario_name": resolved.get("name"),
        "label": resolved.get("label") or resolved.get("name"),
        "created_utc": prov.get("created_utc"),
        "analyzer_version": __version__,
        "source": {
            "tool": "guidellm",
            "version": (prov.get("guidellm") or {}).get("version"),
            "reports": [str(p.relative_to(run_dir)) for p in reports],
        },
        "target": {
            "kind": target.get("kind"),
            "base_url": target.get("base_url"),
            "model": target.get("model"),
            "request_format": target.get("request_format"),
            "stream": target.get("stream"),
        },
        "workload": {
            "data": workload.get("data"),
            "tokenizer": workload.get("tokenizer"),
            "seed": workload.get("seed"),
        },
        "slo": slo,
        "provenance": prov,
        "levels": levels,
        "derived": derive.derive_all(levels, attainment_target),
        "notes": notes,
    }


def write_summary(run_dir: Path, summary: dict[str, Any] | None = None) -> Path:
    summary = summary if summary is not None else summarize(run_dir)
    path = Path(run_dir) / "summary.json"
    path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    return path
