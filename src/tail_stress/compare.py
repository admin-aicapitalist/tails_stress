"""Compare runs, and refuse to make incomparable ones look comparable.

The guard matters more than the arithmetic here. Two runs at different prompt
sizes, different SLOs or against different models will happily produce a clean
table of deltas that means nothing. Those differences become a loud warning
that travels with the data into the dashboard.
"""

import json
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "tail_stress.compare/1"

RATE_TOLERANCE = 0.05


def _load(path: Path) -> dict[str, Any]:
    path = Path(path)
    if path.is_dir():
        path = path / "summary.json"
    return json.loads(path.read_text())


def compatibility_warnings(summaries: list[dict]) -> list[str]:
    warnings: list[str] = []
    if len(summaries) < 2:
        return warnings

    def _differs(label: str, extract) -> None:
        values = {json.dumps(extract(s), sort_keys=True) for s in summaries}
        if len(values) > 1:
            shown = ", ".join(sorted(values)[:3])
            warnings.append(f"runs differ in {label} ({shown}) — not directly comparable")

    _differs("target.model", lambda s: (s.get("target") or {}).get("model"))
    _differs("workload.data", lambda s: (s.get("workload") or {}).get("data"))
    _differs(
        "slo",
        lambda s: {k: v for k, v in (s.get("slo") or {}).items() if k != "attainment_target"},
    )
    return warnings


def _achieved(level: dict) -> float | None:
    return (level.get("achieved") or {}).get("request_rate_mean")


def _align(summaries: list[dict]) -> list[float]:
    """Union of achieved rates, collapsing near-duplicates."""
    rates: list[float] = []
    for summary in summaries:
        for level in summary.get("levels") or []:
            rate = _achieved(level)
            if rate is None:
                continue
            if not any(abs(rate - r) <= RATE_TOLERANCE * max(rate, r, 1e-9) for r in rates):
                rates.append(rate)
    return sorted(rates)


def _nearest(summary: dict, rate: float) -> tuple[dict | None, bool]:
    best, best_delta = None, None
    for level in summary.get("levels") or []:
        achieved = _achieved(level)
        if achieved is None:
            continue
        delta = abs(achieved - rate)
        if best_delta is None or delta < best_delta:
            best, best_delta = level, delta
    if best is None or best_delta is None:
        return None, False
    exact = best_delta <= RATE_TOLERANCE * max(rate, 1e-9)
    return best, exact


def compare(paths: list[Path], metric: str = "ttft_ms", pct: str = "p99") -> dict[str, Any]:
    summaries = [_load(Path(p)) for p in paths]
    warnings = compatibility_warnings(summaries)

    rows = []
    for rate in _align(summaries):
        by_run: dict[str, Any] = {}
        for summary in summaries:
            level, exact = _nearest(summary, rate)
            if level is None:
                continue
            by_run[summary["run_id"]] = {
                "achieved_rate": _achieved(level),
                "aligned": "exact" if exact else "approximate",
                f"{metric}.{pct}": ((level.get("metrics") or {}).get(metric) or {}).get(pct),
                "slo_attainment": (level.get("slo") or {}).get("attainment"),
                "goodput_rps": (level.get("slo") or {}).get("goodput_rps"),
                "error_rate": level.get("error_rate"),
            }
        if by_run:
            rows.append({"rate": rate, "by_run": by_run})
        if any(v["aligned"] == "approximate" for v in by_run.values()):
            note = "some rows aligned by nearest achieved rate, not exact match"
            if note not in warnings:
                warnings.append(note)

    return {
        "schema_version": SCHEMA_VERSION,
        "metric": f"{metric}.{pct}",
        "runs": [
            {
                "run_id": s["run_id"],
                "label": s.get("label"),
                "model": (s.get("target") or {}).get("model"),
                "derived": s.get("derived"),
            }
            for s in summaries
        ],
        "rows": rows,
        "warnings": warnings,
    }


def format_table(result: dict[str, Any]) -> str:
    """Plain-text table. Stdlib only, matching plain reporting style."""
    runs = [r["run_id"] for r in result["runs"]]
    labels = {r["run_id"]: (r.get("label") or r["run_id"])[:22] for r in result["runs"]}
    metric = result["metric"]

    lines = []
    for warning in result["warnings"]:
        lines.append(f"  !  {warning}")
    if result["warnings"]:
        lines.append("")

    header = f"{'rate':>8} | " + " | ".join(f"{labels[r]:>22}" for r in runs)
    lines.append(f"{metric} by achieved request rate")
    lines.append(header)
    lines.append("-" * len(header))
    for row in result["rows"]:
        cells = []
        for run in runs:
            entry = row["by_run"].get(run)
            if entry is None:
                cells.append(f"{'-':>22}")
                continue
            value = entry.get(metric)
            mark = "" if entry["aligned"] == "exact" else "~"
            cells.append(f"{(f'{value:.1f}' if value is not None else '-') + mark:>22}")
        lines.append(f"{row['rate']:>8.2f} | " + " | ".join(cells))

    lines.append("")
    lines.append(f"{'max rate meeting SLO':>28} | " + " | ".join(
        f"{str((r['derived'] or {}).get('max_rate_meeting_slo', {}).get('value')):>22}" for r in result["runs"]
    ))
    lines.append(f"{'knee':>28} | " + " | ".join(
        f"{str((r['derived'] or {}).get('knee', {}).get('value')):>22}" for r in result["runs"]
    ))
    return "\n".join(lines)
