"""Publish normalized summaries into the dashboard's static data directory."""

import json
from pathlib import Path
from typing import Any

from tail_stress.analyze import SCHEMA_VERSION
from tail_stress.redact import redact_summary


def _index_entry(summary: dict[str, Any], filename: str) -> dict[str, Any]:
    derived = summary.get("derived") or {}
    return {
        "run_id": summary["run_id"],
        "label": summary.get("label"),
        "scenario_name": summary.get("scenario_name"),
        "created_utc": summary.get("created_utc"),
        "model": (summary.get("target") or {}).get("model"),
        "base_url": (summary.get("target") or {}).get("base_url"),
        "n_levels": len(summary.get("levels") or []),
        "slo": summary.get("slo"),
        "max_rate_meeting_slo": (derived.get("max_rate_meeting_slo") or {}).get("value"),
        "knee": (derived.get("knee") or {}).get("value"),
        "file": filename,
    }


def ingest(run_dirs: list[Path], out_dir: Path, *, redact: bool = True) -> Path:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    entries: list[dict[str, Any]] = []
    for run_dir in run_dirs:
        run_dir = Path(run_dir)
        summary_path = run_dir if run_dir.is_file() else run_dir / "summary.json"
        if not summary_path.exists():
            print(f"  skip {run_dir.name}: no summary.json")
            continue
        summary = json.loads(summary_path.read_text())
        if summary.get("schema_version") != SCHEMA_VERSION:
            print(f"  skip {run_dir.name}: schema {summary.get('schema_version')!r} != {SCHEMA_VERSION!r}")
            continue
        if redact:
            summary = redact_summary(summary)
        filename = f"{summary['run_id']}.json"
        (out_dir / filename).write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
        entries.append(_index_entry(summary, filename))
        print(f"  + {summary['run_id']}{' (redacted)' if redact else ''}")

    entries.sort(key=lambda e: e.get("created_utc") or "", reverse=True)
    index_path = out_dir / "index.json"
    index_path.write_text(
        json.dumps({"schema_version": SCHEMA_VERSION, "runs": entries}, indent=2) + "\n"
    )
    return index_path
