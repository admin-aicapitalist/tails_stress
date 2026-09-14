"""Turn a real GuideLLM report into a committed test fixture.

Per-request records are trimmed to the fields the reader consumes and capped
per status. Trimming is not just about repo size: it proves the analyzer reads
only aggregates and the fields it declares, because a fixture stripped of
everything else still has to produce the same summary.
"""

import json
import sys
from pathlib import Path

KEEP_RECORD = (
    "request_latency", "time_to_first_token_ms", "time_per_output_token_ms",
    "inter_token_latency_ms", "prompt_tokens", "output_tokens",
)
MAX_RECORDS = 12

# Keep only the metric blocks the reader declares plus the counts. This keeps
# the fixture small AND makes it a standing assertion that nothing downstream
# secretly depends on a field the reader never named.
KEEP_METRICS = ("request_totals",)


def trim(payload: dict) -> dict:
    from tail_stress.reader import METRIC_MAP

    keep_metrics = set(KEEP_METRICS) | {key for key, _ in METRIC_MAP.values()}
    for bench in payload.get("benchmarks") or []:
        metrics = bench.get("metrics")
        if isinstance(metrics, dict):
            bench["metrics"] = {k: v for k, v in metrics.items() if k in keep_metrics}
        requests = bench.get("requests") or {}
        for status in ("successful", "errored", "incomplete"):
            rows = requests.get(status)
            if isinstance(rows, list):
                requests[status] = [
                    {k: row.get(k) for k in KEEP_RECORD if k in row}
                    for row in rows[:MAX_RECORDS]
                ]
        # scheduler_state carries large progress structures the reader never
        # touches; dropping them keeps the fixture reviewable in a diff.
        bench.pop("scheduler_state", None)
        cfg = bench.get("config") or {}
        backend = cfg.get("backend")
        if isinstance(backend, dict):
            # Never let a real target or credential reach a committed fixture.
            backend.pop("api_key", None)
            if "target" in backend:
                backend["target"] = "http://fixture.invalid"
    return payload


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("usage: make_fixture.py <benchmarks.json> <out.json>", file=sys.stderr)
        return 2
    payload = trim(json.loads(Path(argv[1]).read_text()))
    out = Path(argv[2])
    out.write_text(json.dumps(payload, indent=1, sort_keys=True) + "\n")
    size_kb = out.stat().st_size / 1024
    print(f"wrote {out} ({size_kb:.0f} KB, {len(payload.get('benchmarks') or [])} benchmarks)")
    if size_kb > 400:
        print("warning: fixture is large; lower MAX_RECORDS", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
