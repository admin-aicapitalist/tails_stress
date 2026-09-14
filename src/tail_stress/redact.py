"""Strip identifying strings from summaries before they leave this machine.

A summary is built for reproducibility, so it carries the GCP project id, the
machine hostname, the operator's account and absolute home paths. All of that
is useful in `results/` and none of it should be on a URL someone else can
open. The measurements are untouched — only the identifying strings go, so a
redacted dashboard is visually identical to the private one.
"""

import json
import re
from typing import Any

PROJECT_PLACEHOLDER = "PROJECT"
REDACTED = "REDACTED"

_PROJECT_IN_URL = re.compile(r"(/projects/)([^/]+)")
_HOME = re.compile(r"/home/[^/\s\"]+")


def _scrub_text(value: str, extra: list[str]) -> str:
    value = _PROJECT_IN_URL.sub(rf"\1{PROJECT_PLACEHOLDER}", value)
    value = _HOME.sub("/home/USER", value)
    for needle in extra:
        if needle:
            value = value.replace(needle, REDACTED)
    return value


def _walk(node: Any, extra: list[str]) -> Any:
    if isinstance(node, str):
        return _scrub_text(node, extra)
    if isinstance(node, dict):
        return {k: _walk(v, extra) for k, v in node.items()}
    if isinstance(node, list):
        return [_walk(v, extra) for v in node]
    return node


def redact_summary(summary: dict[str, Any]) -> dict[str, Any]:
    """Return a copy with identifying values replaced.

    Hostname and account are collected first so they can be removed everywhere
    they appear, not just in the field they were read from — they turn up in
    log paths and provenance alike.
    """
    prov = summary.get("provenance") or {}
    host = prov.get("host") or {}
    auth = prov.get("auth") or {}
    extra = [
        str(host.get("hostname") or ""),
        str(host.get("user") or ""),
        str(auth.get("principal") or ""),
    ]

    out = _walk(json.loads(json.dumps(summary)), [e for e in extra if e])

    out_prov = out.get("provenance") or {}
    if out_prov.get("host"):
        out_prov["host"]["hostname"] = REDACTED
        out_prov["host"]["user"] = REDACTED
    if out_prov.get("auth") and "principal" in out_prov["auth"]:
        out_prov["auth"]["principal"] = REDACTED
    out["redacted"] = True
    return out
