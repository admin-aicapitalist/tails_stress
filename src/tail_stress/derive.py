"""The numbers a writeup actually quotes.

Each of these is a stated convention, not a physical constant. The method is
recorded alongside the value in summary.json so a chart can label how its
marker was chosen, and so a reader can disagree with the rule rather than
having to reverse-engineer it.

Stdlib only, nearest-rank style, matching its nearest-rank metrics.
"""

from typing import Any

ATTAINMENT_DEFAULT = 0.99
KNEE_FACTOR_DEFAULT = 2.0


def _achieved(level: dict) -> float | None:
    return (level.get("achieved") or {}).get("request_rate_mean")


def _pct(level: dict, metric: str, pct: str) -> float | None:
    return ((level.get("metrics") or {}).get(metric) or {}).get(pct)


def max_rate_meeting_slo(levels: list[dict], target: float = ATTAINMENT_DEFAULT) -> dict[str, Any]:
    """Highest achieved rate whose SLO attainment still clears the target.

    Scanned from the highest load downward, so one noisy dip at low load does
    not truncate the answer the way a scan-until-first-failure would.
    """
    ranked = sorted(
        (lvl for lvl in levels if _achieved(lvl) is not None),
        key=lambda lvl: _achieved(lvl) or 0.0,
        reverse=True,
    )
    for lvl in ranked:
        attainment = (lvl.get("slo") or {}).get("attainment")
        if attainment is not None and attainment >= target:
            return {
                "value": _achieved(lvl),
                "level_index": lvl.get("index"),
                "method": f"highest achieved request rate with slo.attainment >= {target}",
            }
    return {
        "value": None,
        "level_index": None,
        "method": f"no level reached slo.attainment >= {target}",
    }


def knee(
    levels: list[dict],
    metric: str = "ttft_ms",
    pct: str = "p99",
    factor: float = KNEE_FACTOR_DEFAULT,
) -> dict[str, Any]:
    """Load at which the tail detaches from its unloaded baseline.

    Baseline is the metric at the lowest-load level. The knee is the last level
    still within `factor` x baseline; the first level beyond it is where the
    tail broke. Returns nulls rather than guessing when there are too few
    levels or no baseline.
    """
    usable = [lvl for lvl in levels if _achieved(lvl) is not None and _pct(lvl, metric, pct) is not None]
    if len(usable) < 3:
        return {"value": None, "metric": f"{metric}.{pct}", "method": "needs at least 3 usable levels"}

    usable.sort(key=lambda lvl: _achieved(lvl) or 0.0)
    baseline = _pct(usable[0], metric, pct)
    if not baseline:
        return {"value": None, "metric": f"{metric}.{pct}", "method": "baseline level has no value"}

    threshold = factor * baseline
    last_ok = None
    broke = False
    for lvl in usable:
        if (_pct(lvl, metric, pct) or 0.0) <= threshold:
            last_ok = lvl
        else:
            broke = True
            break

    if not broke:
        # Every level stayed inside the threshold. The knee is beyond the load
        # we actually offered; reporting the top rate would invent one.
        return {
            "value": None,
            "level_index": None,
            "metric": f"{metric}.{pct}",
            "baseline": baseline,
            "threshold": threshold,
            "factor": factor,
            "method": (
                f"no knee within the tested range — {metric}.{pct} stayed below "
                f"{factor}x baseline up to {_achieved(usable[-1]):.2f} req/s"
            ),
        }

    return {
        "value": _achieved(last_ok) if last_ok is not None else None,
        "level_index": last_ok.get("index") if last_ok is not None else None,
        "metric": f"{metric}.{pct}",
        "baseline": baseline,
        "threshold": threshold,
        "factor": factor,
        "method": f"highest achieved rate with {metric}.{pct} <= {factor}x the lowest-load baseline",
    }


def max_goodput(levels: list[dict]) -> dict[str, Any]:
    best = None
    for lvl in levels:
        value = (lvl.get("slo") or {}).get("goodput_rps")
        if value is not None and (best is None or value > (best.get("slo") or {}).get("goodput_rps", 0.0)):
            best = lvl
    if best is None:
        return {"value": None, "level_index": None}
    return {"value": (best.get("slo") or {}).get("goodput_rps"), "level_index": best.get("index")}


def saturation_detected(levels: list[dict]) -> dict[str, Any]:
    """True when offering more load stops buying throughput.

    Two independent signals: achieved rate going backwards as offered load
    rises, or the error rate climbing past 1%. Both are reported, because on a
    throttled endpoint the second fires without the first and means something
    quite different.
    """
    ordered = [lvl for lvl in levels if _achieved(lvl) is not None]
    ordered.sort(key=lambda lvl: lvl.get("index", 0))
    regressed = False
    peak = 0.0
    for lvl in ordered:
        rate = _achieved(lvl) or 0.0
        if rate < peak * 0.95:
            regressed = True
        peak = max(peak, rate)
    high_errors = any((lvl.get("error_rate") or 0.0) > 0.01 for lvl in levels)
    return {
        "value": regressed or high_errors,
        "throughput_regressed": regressed,
        "error_rate_above_1pct": high_errors,
    }


def tail_amplification(levels: list[dict], metric: str = "ttft_ms") -> dict[str, Any]:
    """How much worse the tail is than the median, at the lowest load.

    Measured unloaded on purpose: it isolates the endpoint's inherent variance
    from anything queueing adds.
    """
    usable = [lvl for lvl in levels if _achieved(lvl) is not None]
    if not usable:
        return {"p99_over_p50": None, "p999_over_p50": None}
    baseline = min(usable, key=lambda lvl: _achieved(lvl) or 0.0)
    p50 = _pct(baseline, metric, "p50")
    if not p50:
        return {"p99_over_p50": None, "p999_over_p50": None}
    p99, p999 = _pct(baseline, metric, "p99"), _pct(baseline, metric, "p999")
    return {
        "metric": metric,
        "level_index": baseline.get("index"),
        "p99_over_p50": round(p99 / p50, 4) if p99 else None,
        "p999_over_p50": round(p999 / p50, 4) if p999 else None,
    }


def derive_all(levels: list[dict], attainment_target: float = ATTAINMENT_DEFAULT) -> dict[str, Any]:
    return {
        "attainment_target": attainment_target,
        "max_rate_meeting_slo": max_rate_meeting_slo(levels, attainment_target),
        "knee": knee(levels),
        "max_goodput": max_goodput(levels),
        "saturation": saturation_detected(levels),
        "tail_amplification": tail_amplification(levels),
    }
