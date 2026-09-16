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


def _decay_target(args) -> tuple[str, str, bool]:
    """Resolve the endpoint, wire format and auth style for a decay target.

    The URL builders live in the server module and are imported rather than
    re-implemented: two sources of truth for endpoint construction is how a
    wrong route ends up looking like a wrong model id.
    """
    from tail_stress.server.app import anthropic_vertex_endpoint, cloudflare_endpoint, endpoint_for

    if args.base_url:
        return args.base_url, ("anthropic" if args.provider == "anthropic_vertex" else "openai"), \
            args.provider in ("vertex", "anthropic_vertex")
    if args.provider == "anthropic_vertex":
        url = anthropic_vertex_endpoint(args.region, args.model, args.project or "")
        if not url:
            raise RunError("anthropic_vertex needs --project or GCP_PROJECT_ID")
        return url, "anthropic", True
    if args.provider == "cloudflare":
        if not args.account_id:
            raise RunError("cloudflare needs --account-id")
        return cloudflare_endpoint(args.account_id), "openai", False
    if args.provider == "openai_compatible":
        raise RunError("openai_compatible needs an explicit --base-url")
    url = endpoint_for(args.region, args.project or "")
    if not url:
        raise RunError("vertex needs --project or GCP_PROJECT_ID")
    return url, "openai", True


def cmd_decay(args) -> int:
    import asyncio
    import os

    import google.auth.exceptions

    from tail_stress.server.auth import GoogleTokenProvider, NoAuthProvider, StaticTokenProvider
    from tail_stress.server.decay import DEFAULT_GAPS_S, estimate_duration_s
    from tail_stress.server.driver import DriverError, RunParams, run_decay_live

    args.project = args.project or os.environ.get("GCP_PROJECT_ID", "")
    gaps = tuple(float(g) for g in args.gaps.split(",")) if args.gaps else DEFAULT_GAPS_S
    if list(gaps) != sorted(gaps) or any(g < 0 for g in gaps):
        raise RunError("gaps must be ascending and non-negative")

    base_url, wire_format, vertex_auth = _decay_target(args)
    estimated = estimate_duration_s(gaps)
    print(f"tail-stress decay — {args.model}")
    print(f"  endpoint   {base_url}")
    print(f"  family     {args.family}   ttl {args.ttl}   floor {args.min_read_tokens} tokens")
    print(f"  gaps       {', '.join(str(int(g)) for g in gaps)} s")
    # A decay grid is almost entirely waiting, and an hour-long gap looks
    # identical to a hung process. Say the cost before spending it.
    print(f"  estimated  {estimated / 60:.0f} min ({estimated / 3600:.1f} h), "
          f"{2 * len(gaps)} requests")
    if args.dry_run:
        print("\ndry run — nothing sent")
        return 0

    params = RunParams(
        base_url=base_url, model=args.model, family=args.family,
        output_tokens=args.output_tokens,
        # On Vertex the Anthropic route carries the model *and* the verb in the
        # path, so nothing may be appended — a stray /chat/completions here
        # returns a 404 that reads exactly like a wrong model id.
        request_format="" if args.provider == "anthropic_vertex" else args.request_format,
        wire_format=wire_format, vertex_auth=vertex_auth, cache_ttl=args.ttl,
    )
    if args.api_key_env:
        # Read from the environment, never taken as an argument: a credential on
        # argv is visible in `ps` and lands in shell history.
        key = os.environ.get(args.api_key_env, "")
        if not key:
            raise RunError(f"${args.api_key_env} is empty")
        tokens = StaticTokenProvider(key)
    elif vertex_auth:
        tokens = GoogleTokenProvider()
    else:
        # A target that needs a bearer and was given none fails per request with
        # a 401, which a decay grid would faithfully record as an hour of
        # cache misses. Say so now instead.
        if args.provider == "cloudflare":
            raise RunError("cloudflare needs --api-key-env NAME holding an API token")
        tokens = NoAuthProvider()

    async def go() -> dict:
        stop = asyncio.Event()
        curve: dict = {}
        async for ev in run_decay_live(params, tokens, stop, gaps_s=gaps,
                                       min_read_tokens=args.min_read_tokens):
            if ev["type"] == "progress":
                print(f"  · {ev['message']}", flush=True)
            elif ev["type"] == "finished":
                curve = ev["curve"]
        return curve

    try:
        curve = asyncio.run(go())
    except DriverError as exc:
        raise RunError(str(exc)) from exc
    except google.auth.exceptions.DefaultCredentialsError as exc:
        raise RunError(
            f"{exc}\n  run: gcloud auth application-default login"
        ) from exc

    knee = curve["knee"]
    print("\nresult")
    print(f"  probes     {knee['probes_usable']} usable, {knee['probes_failed']} failed, "
          f"of {knee['probes_total']}")
    if not knee["observable"]:
        # TTFT alone cannot separate a cold cache from a busy server, so there
        # is nothing to report rather than a curve shaped like one.
        print("  cache      not observable — this provider reports no cache usage")
    elif knee["withheld"]:
        print(f"  knee       withheld — {knee['withheld']}")
    elif knee["knee_between_s"]:
        lo, hi = knee["knee_between_s"]
        print(f"  knee       between {lo:.0f}s and {hi:.0f}s")
    elif knee["survived_to_s"] is not None:
        print(f"  knee       none observed — still hitting at {knee['survived_to_s']:.0f}s")
    elif knee["probes_below_floor"]:
        # Not the same as "the cache never survived": nothing here was a clean
        # miss, the reads were simply too small to be the prefix. Saying "no
        # gap hit" would read as a decay result rather than a failed one.
        print(f"  knee       no measurement — {knee['probes_below_floor']} probe(s) read "
              f"fewer than {knee['min_read_tokens']} cached tokens, which is noise "
              f"rather than a prefix read")
    else:
        print("  knee       none observed — no gap hit")

    if args.out:
        Path(args.out).write_text(json.dumps(curve, indent=2) + "\n")
        print(f"  written    {args.out}")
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

    p = sub.add_parser("decay", help="measure how long a prefix cache survives idleness")
    p.add_argument("--model", required=True)
    p.add_argument("--provider", default="vertex",
                   choices=["vertex", "anthropic_vertex", "cloudflare", "openai_compatible"])
    p.add_argument("--region", default="global")
    p.add_argument("--project", help="GCP project (default: $GCP_PROJECT_ID)")
    p.add_argument("--base-url", help="explicit endpoint, wins over --provider/--region")
    p.add_argument("--account-id", help="cloudflare only")
    p.add_argument("--request-format", default="/chat/completions")
    p.add_argument("--family", default="retrieval",
                   help="prompt shape; retrieval has the large prefix that makes a read unambiguous")
    p.add_argument("--ttl", default="5m", help="cache TTL to request (anthropic: 5m or 1h)")
    p.add_argument("--gaps", help="comma-separated idle gaps in seconds")
    p.add_argument("--min-read-tokens", type=int, default=256,
                   help="cached tokens a hit must read to count, so noise cannot define the knee")
    p.add_argument("--output-tokens", type=int, default=512)
    p.add_argument("--api-key-env", metavar="NAME",
                   help="env var holding a bearer token (never pass the key itself)")
    p.add_argument("--out", help="write the curve as JSON here")
    p.add_argument("--dry-run", action="store_true", help="print the plan and exit")
    p.set_defaults(func=cmd_decay)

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
