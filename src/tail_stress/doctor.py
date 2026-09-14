"""Preflight: answer 'will this run work, and what will it cost' without spending."""

import json
import shutil
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from tail_stress import duration, provenance
from tail_stress.auth import AuthError, build_provider
from tail_stress.config import Scenario
from tail_stress.flags import expand_levels

OK, WARN, FAIL = "ok", "warn", "fail"


def _check(name: str, status: str, detail: str) -> dict[str, str]:
    return {"check": name, "status": status, "detail": detail}


def probe_endpoint(scenario: Scenario, api_key: str | None, timeout: int = 20) -> dict[str, Any]:
    """One streaming request. Asserts frames > 1, not merely HTTP 200.

    A buffered response would make TTFT and ITL meaningless while still
    returning 200, so chunk count is the thing actually worth checking.
    """
    url = scenario.target.base_url.rstrip("/") + scenario.target.request_format
    body = {
        "model": scenario.target.model,
        "messages": [{"role": "user", "content": "count to five"}],
        "max_tokens": 24,
        "stream": True,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            **({"Authorization": f"Bearer {api_key}"} if api_key else {}),
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            frames = sum(1 for line in resp if line.startswith(b"data:"))
        return {"ok": True, "status": resp.status, "frames": frames, "url": url}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        return {"ok": False, "status": exc.code, "error": detail, "url": url}
    except (urllib.error.URLError, OSError) as exc:
        return {"ok": False, "status": None, "error": str(exc), "url": url}


def run(scenario: Scenario, *, probe: bool = True) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []

    gbin = scenario.runtime.guidellm_bin or shutil.which("guidellm")
    results.append(
        _check("guidellm", OK if gbin else FAIL,
               gbin or "not on PATH — run: uv sync --group bench")
    )
    info = provenance.guidellm_info()
    if info["version"]:
        results.append(_check("guidellm version", OK, info["version"]))

    gpu = provenance.gpu_info()
    results.append(
        _check("gpu", OK if gpu.get("driver_reachable") else WARN,
               ", ".join(gpu.get("gpus", [])) or gpu.get("reason", "unavailable"))
    )

    api_key = None
    try:
        provider = build_provider(scenario.auth)
        token = provider.token(force_refresh=True)
        if token is None:
            results.append(_check("auth", OK, "no auth required for this target"))
        else:
            api_key = token.value
            remaining = token.remaining_s()
            results.append(
                _check("auth", OK if remaining > 300 else WARN,
                       f"{token.source}: {remaining:.0f}s remaining ({token.expiry_source} expiry)")
            )
    except AuthError as exc:
        results.append(_check("auth", FAIL, str(exc)))
        token = None

    levels = expand_levels(scenario)
    est = duration.estimate(scenario, levels)
    results.append(
        _check("projected duration", OK,
               f"{est.total_s:.0f}s total over {est.levels} level(s), {est.per_level_s:.0f}s each")
    )
    results.append(
        _check("projected tokens", OK,
               f"{est.total_tokens:,} ({est.prompt_tokens:,} prompt + {est.output_tokens:,} output)")
    )

    cap = scenario.budget.max_total_tokens
    if cap is not None:
        results.append(
            _check("token budget", OK if est.total_tokens <= cap else FAIL,
                   f"{est.total_tokens:,} of {cap:,}")
        )

    if token is not None:
        try:
            duration.check_token_budget(est, token, split=(scenario.load.split == "always"))
            results.append(_check("token lifetime", OK, "run fits inside the token's lifetime"))
        except duration.TokenBudgetError as exc:
            results.append(_check("token lifetime", FAIL, str(exc).splitlines()[0]))

    if probe:
        result = probe_endpoint(scenario, api_key)
        if result["ok"] and result["frames"] > 1:
            results.append(
                _check("endpoint", OK,
                       f"HTTP {result['status']}, {result['frames']} SSE frames — streaming works")
            )
        elif result["ok"]:
            results.append(
                _check("endpoint", WARN,
                       f"HTTP {result['status']} but only {result['frames']} frame(s) — "
                       "response may be buffered, which makes TTFT and ITL meaningless")
            )
        else:
            results.append(
                _check("endpoint", FAIL,
                       f"HTTP {result['status']}: {result.get('error', '')[:200]}")
            )
    return results


def format_results(results: list[dict[str, str]]) -> str:
    glyph = {OK: "ok  ", WARN: "warn", FAIL: "FAIL"}
    return "\n".join(f"  [{glyph[r['status']]}] {r['check']:<20} {r['detail']}" for r in results)
