"""The only module that knows GuideLLM's field names.

Everything downstream consumes `RawBenchmark`. Confining the coupling here is
what lets a GuideLLM upgrade be a one-file fix instead of a silent change in
the meaning of a published chart.

Layout confirmed against 0.7.3 (notes/guidellm-0.7.3-probe.md):

    {metadata, config, benchmarks: [
        {type_, config: {strategy, constraints, ...}, metrics: {...},
         requests: {successful, errored, incomplete, total},
         start_time, end_time, duration, warmup_duration, cooldown_duration}
    ]}

Each entry in `metrics` is keyed by request status, and each status block is
`{mean, median, mode, variance, std_dev, min, max, count, total_sum,
percentiles: {p001..p999}, pdf}` — note `std_dev`, and note that percentiles
are nested rather than flat.
"""

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Canonical name -> (guidellm key, multiplier to reach the canonical unit).
#
# request_latency is the trap: GuideLLM reports it in SECONDS while every
# neighbouring latency is already milliseconds.
METRIC_MAP: dict[str, tuple[str, float]] = {
    "ttft_ms": ("time_to_first_token_ms", 1.0),
    "itl_ms": ("inter_token_latency_ms", 1.0),
    "tpot_ms": ("time_per_output_token_ms", 1.0),
    "e2e_ms": ("request_latency", 1000.0),
    "request_rate": ("requests_per_second", 1.0),
    "concurrency": ("request_concurrency", 1.0),
    "prompt_tokens": ("prompt_token_count", 1.0),
    "output_tokens": ("output_token_count", 1.0),
    "total_tokens": ("total_token_count", 1.0),
    "output_tokens_per_s": ("output_tokens_per_second", 1.0),
    "total_tokens_per_s": ("tokens_per_second", 1.0),
}

PERCENTILES = ("p001", "p01", "p05", "p10", "p25", "p50", "p75", "p90", "p95", "p99", "p999")

# Per-request fields we keep. GuideLLM 0.7.3 computes no SLO attainment or
# goodput of its own (verified by grep over the installed package - the
# service_level_objectives docs describe an unreleased main-branch feature), so
# tail_stress derives them from these records instead. Keeping only the fields
# actually needed avoids carrying prompt and completion text into memory.
RECORD_FIELDS: dict[str, tuple[str, float]] = {
    "ttft_ms": ("time_to_first_token_ms", 1.0),
    "tpot_ms": ("time_per_output_token_ms", 1.0),
    "itl_ms": ("inter_token_latency_ms", 1.0),
    "e2e_ms": ("request_latency", 1000.0),
    "prompt_tokens": ("prompt_tokens", 1.0),
    "output_tokens": ("output_tokens", 1.0),
}


@dataclass
class Stat:
    mean: float | None = None
    median: float | None = None
    std_dev: float | None = None
    variance: float | None = None
    min: float | None = None
    max: float | None = None
    count: int | None = None
    total_sum: float | None = None
    percentiles: dict[str, float | None] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Every Stat carries every percentile key, present or null. A missing
        # key and a null value are the same fact to a consumer, and having only
        # one representation of it keeps `stat.percentiles["p99"]` from raising
        # on exactly the reports where something already went wrong.
        for name in PERCENTILES:
            self.percentiles.setdefault(name, None)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "mean": self.mean,
            "median": self.median,
            "std_dev": self.std_dev,
            "variance": self.variance,
            "min": self.min,
            "max": self.max,
            "count": self.count,
            "total_sum": self.total_sum,
        }
        out.update({p: self.percentiles.get(p) for p in PERCENTILES})
        return out


@dataclass
class RawBenchmark:
    profile_kind: str
    requested_rate: float | None
    requested_concurrency: int | None
    start_time: float | None
    end_time: float | None
    duration: float | None
    warmup_duration: float | None
    counts: dict[str, int]
    metrics: dict[str, Stat]
    records: dict[str, list[dict[str, float | None]]]
    notes: list[str] = field(default_factory=list)


def _scale(value: Any, factor: float) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value) * factor
    except (TypeError, ValueError):
        return None


def _stat(block: Any, factor: float) -> Stat | None:
    """One status block -> Stat, scaled into the canonical unit."""
    if not isinstance(block, dict):
        return None
    pct_src = block.get("percentiles") or {}
    return Stat(
        mean=_scale(block.get("mean"), factor),
        median=_scale(block.get("median"), factor),
        std_dev=_scale(block.get("std_dev"), factor),
        # Variance is in squared units, so it scales by the square.
        variance=_scale(block.get("variance"), factor * factor),
        min=_scale(block.get("min"), factor),
        max=_scale(block.get("max"), factor),
        count=int(block["count"]) if isinstance(block.get("count"), (int, float)) else None,
        total_sum=_scale(block.get("total_sum"), factor),
        percentiles={p: _scale(pct_src.get(p), factor) for p in PERCENTILES},
    )


def _records(bench: dict) -> dict[str, list[dict[str, float | None]]]:
    """Per-request latencies, by request status.

    `bench["requests"]` holds the records; the counts live in
    `metrics.request_totals`. Conflating the two is an easy mistake because
    both are keyed successful/errored/incomplete.
    """
    src = bench.get("requests") or {}
    out: dict[str, list[dict[str, float | None]]] = {}
    for status in ("successful", "errored", "incomplete"):
        rows = src.get(status)
        if not isinstance(rows, list):
            out[status] = []
            continue
        out[status] = [
            {name: _scale(row.get(key), factor) for name, (key, factor) in RECORD_FIELDS.items()}
            for row in rows
            if isinstance(row, dict)
        ]
    return out


def _strategy(cfg: dict) -> tuple[str, float | None, int | None]:
    strategy = cfg.get("strategy") or {}
    kind = strategy.get("type_") or strategy.get("kind") or cfg.get("profile", {}).get("kind") or "unknown"
    rate = strategy.get("rate")
    conc = strategy.get("streams", strategy.get("max_concurrency"))
    return (
        str(kind),
        float(rate) if isinstance(rate, (int, float)) else None,
        int(conc) if isinstance(conc, (int, float)) else None,
    )


def parse_report(payload: dict, *, status: str = "successful") -> list[RawBenchmark]:
    """Flatten a report into one RawBenchmark per load level.

    A sweep produces many benchmarks inside one file; a single-strategy run
    produces one. Callers never need to know which.
    """
    out: list[RawBenchmark] = []
    for bench in payload.get("benchmarks") or []:
        if not isinstance(bench, dict):
            continue
        cfg = bench.get("config") or {}
        src = bench.get("metrics") or {}
        notes: list[str] = []

        metrics: dict[str, Stat] = {}
        for canonical, (key, factor) in METRIC_MAP.items():
            node = src.get(key)
            if node is None:
                notes.append(f"metric {key!r} absent from report; {canonical} is null")
                metrics[canonical] = Stat()
                continue
            # Token-count and rate metrics are meaningful across all requests;
            # latency is only meaningful for requests that actually returned.
            block = node.get(status) if isinstance(node, dict) else None
            stat = _stat(block, factor)
            if stat is None:
                notes.append(f"metric {key!r} has no {status!r} block; {canonical} is null")
                stat = Stat()
            metrics[canonical] = stat

        kind, rate, conc = _strategy(cfg)
        counts_src = src.get("request_totals") or {}
        counts = {
            k: int(counts_src.get(k) or 0)
            for k in ("successful", "errored", "incomplete", "total")
        }
        if not counts["total"]:
            counts["total"] = counts["successful"] + counts["errored"] + counts["incomplete"]

        records = _records(bench)
        kept = sum(len(v) for v in records.values())
        if counts["total"] and kept < counts["total"]:
            notes.append(
                f"report retained {kept} of {counts['total']} request records; "
                "SLO attainment is estimated from that sample"
            )

        out.append(
            RawBenchmark(
                profile_kind=kind,
                requested_rate=rate,
                requested_concurrency=conc,
                start_time=bench.get("start_time"),
                end_time=bench.get("end_time"),
                duration=bench.get("duration"),
                warmup_duration=bench.get("warmup_duration"),
                counts=counts,
                metrics=metrics,
                records=records,
                notes=notes,
            )
        )
    return out


def load_report(path: str | Path) -> list[RawBenchmark]:
    """Read a GuideLLM report from disk.

    Plain json on purpose: the analyzer, the tests and CI must all work with
    GuideLLM uninstalled. `load_report_via_api` exists to cross-check this
    against GuideLLM's own model, and the test suite asserts they agree.
    """
    with open(path) as fh:
        return parse_report(json.load(fh))


def load_report_via_api(path: str | Path) -> list[RawBenchmark]:
    """Same, through GuideLLM's documented loader. Requires guidellm installed."""
    from guidellm.benchmark import GenerativeBenchmarksReport

    report = GenerativeBenchmarksReport.load_file(path=str(path))
    benchmarks = []
    for bench in report.benchmarks:
        dumped = bench.model_dump() if hasattr(bench, "model_dump") else vars(bench)
        benchmarks.append(dumped)
    return parse_report({"benchmarks": benchmarks})
