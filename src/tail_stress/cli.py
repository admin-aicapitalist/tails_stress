"""tail-stress command line."""

import argparse
import json
import sys
from pathlib import Path

from tail_stress import __version__, analyze, compare as compare_mod, doctor, ingest as ingest_mod
from tail_stress.auth import AuthError
from tail_stress.config import ConfigError, load_scenario
from tail_stress.duration import CostBudgetError, TokenBudgetError
from tail_stress.runner import RunError, run_scenario


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _results_root(args) -> Path:
    return Path(args.results or repo_root() / "results")


def cmd_doctor(args) -> int:
    scenario = load_scenario(args.scenario)
    print(f"tail-stress doctor — {scenario.name}")
    results = doctor.run(scenario, probe=not args.no_probe)
    print(doctor.format_results(results))
    return 1 if any(r["status"] == doctor.FAIL for r in results) else 0


def cmd_run(args) -> int:
    scenario = load_scenario(args.scenario)
    result = run_scenario(
        scenario,
        results_root=_results_root(args),
        repo_root=repo_root(),
        dry_run=args.dry_run,
        allow_token_overrun=args.allow_token_overrun,
    )
    if args.dry_run:
        return 0
    print(f"\nstate:   {result.state}")
    print(f"results: {result.run_dir}")
    if result.summary_path:
        print(f"summary: {result.summary_path}")
    return 0 if result.state == "completed" else 1


def cmd_analyze(args) -> int:
    for run_dir in args.run_dir:
        path = analyze.write_summary(Path(run_dir))
        summary = json.loads(path.read_text())
        derived = summary["derived"]
        print(f"{summary['run_id']}  ({len(summary['levels'])} levels)")
        print(f"  max rate meeting SLO : {derived['max_rate_meeting_slo']['value']}")
        print(f"  knee ({derived['knee']['metric']})  : {derived['knee']['value']}")
        print(f"  tail p99/p50         : {derived['tail_amplification']['p99_over_p50']}")
        print(f"  -> {path}")
    return 0


def cmd_compare(args) -> int:
    result = compare_mod.compare([Path(p) for p in args.run_dir], metric=args.metric, pct=args.pct)
    print(compare_mod.format_table(result))
    if args.json:
        Path(args.json).write_text(json.dumps(result, indent=2) + "\n")
        print(f"\nwrote {args.json}")
    return 0


def cmd_ingest(args) -> int:
    results_root = _results_root(args)
    run_dirs = [Path(p) for p in args.run_dir] if args.run_dir else sorted(
        d for d in results_root.iterdir() if d.is_dir()
    )
    out = Path(args.out or repo_root() / "web" / "public" / "runs")
    print(f"ingesting {len(run_dirs)} run(s) -> {out}")
    index = ingest_mod.ingest(run_dirs, out, redact=not args.no_redact)
    print(f"wrote {index}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tail-stress", description=__doc__)
    parser.add_argument("--version", action="version", version=f"tail-stress {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--results", help="results root (default: ./results)")

    p = sub.add_parser("doctor", help="preflight checks, spends nothing")
    p.add_argument("scenario")
    p.add_argument("--no-probe", action="store_true", help="skip the live endpoint request")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("run", parents=[common], help="run a scenario")
    p.add_argument("scenario")
    p.add_argument("--dry-run", action="store_true", help="print the plan and exit")
    p.add_argument("--allow-token-overrun", action="store_true",
                   help="proceed even if the run outlives its credential")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("analyze", help="(re)build summary.json for a run")
    p.add_argument("run_dir", nargs="+")
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser("compare", help="compare runs")
    p.add_argument("run_dir", nargs="+")
    p.add_argument("--metric", default="ttft_ms")
    p.add_argument("--pct", default="p99")
    p.add_argument("--json", help="also write compare.json here")
    p.set_defaults(func=cmd_compare)

    p = sub.add_parser("ingest", parents=[common], help="publish summaries to the dashboard")
    p.add_argument("run_dir", nargs="*")
    p.add_argument("--out", help="output dir (default: web/public/runs)")
    p.add_argument("--no-redact", action="store_true",
                   help="keep project id, hostname and account in the published data")
    p.set_defaults(func=cmd_ingest)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (ConfigError, AuthError, RunError, TokenBudgetError, CostBudgetError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
