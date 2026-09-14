"""Everything needed to explain, defend or reproduce a number later.

Each collector is individually guarded: a missing `git`, an unreachable GPU
driver or an absent gcloud must degrade to a recorded null, never abort a run
that is otherwise fine. Absence and failure are kept distinct, because
"no GPU present" and "GPU present but the driver is broken" are different
facts about an experiment.
"""

import getpass
import json
import os
import platform
import shutil
import socket
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tail_stress import __version__


def _run(argv: list[str], timeout: int = 10) -> str | None:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    return (proc.stdout or "").strip() or None


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def git_info(cwd: Path | None = None) -> dict[str, Any]:
    cwd = cwd or Path.cwd()
    if shutil.which("git") is None:
        return {"available": False}
    sha = _run(["git", "-C", str(cwd), "rev-parse", "HEAD"])
    if sha is None:
        return {"available": False}
    status = _run(["git", "-C", str(cwd), "status", "--porcelain"])
    return {
        "available": True,
        "sha": sha,
        "short_sha": sha[:7],
        "branch": _run(["git", "-C", str(cwd), "rev-parse", "--abbrev-ref", "HEAD"]),
        "dirty": bool(status),
    }


def guidellm_info() -> dict[str, Any]:
    import importlib.metadata as md

    try:
        version = md.version("guidellm")
    except md.PackageNotFoundError:
        version = None
    return {"version": version, "binary": shutil.which("guidellm")}


def gpu_info() -> dict[str, Any]:
    """Distinguish 'no nvidia-smi' from 'nvidia-smi cannot reach the driver'."""
    if shutil.which("nvidia-smi") is None:
        return {"present": False, "driver_reachable": False, "reason": "nvidia-smi not installed"}
    out = _run(["nvidia-smi", "--query-gpu=name,driver_version,memory.total", "--format=csv,noheader"])
    if out is None:
        return {"present": True, "driver_reachable": False, "reason": "nvidia-smi failed to reach the driver"}
    gpus = [line.strip() for line in out.splitlines() if line.strip()]
    return {"present": True, "driver_reachable": True, "gpus": gpus}


def host_info() -> dict[str, Any]:
    cpu_model = None
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                cpu_model = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    mem_gb = None
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                mem_gb = round(int(line.split()[1]) / 1024 / 1024, 1)
                break
    except (OSError, ValueError, IndexError):
        pass
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001 - getuser raises bare Exception subclasses
        user = None
    return {
        "hostname": socket.gethostname(),
        "user": user,
        "platform": platform.platform(),
        "cpu_model": cpu_model,
        "cpu_count": os.cpu_count(),
        "mem_total_gb": mem_gb,
    }


def collect(
    *,
    run_id: str,
    scenario,
    target: dict[str, Any],
    auth: dict[str, Any],
    estimate: dict[str, Any],
    secret_mode: str,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    import sys

    return {
        "run_id": run_id,
        "created_utc": utc_now(),
        "tail_stress": {"version": __version__, "git": git_info(repo_root)},
        "guidellm": guidellm_info(),
        "python": {"version": sys.version.split()[0], "executable": sys.executable},
        "host": host_info(),
        "gpu": gpu_info(),
        "scenario": {
            "name": scenario.name,
            "label": scenario.label,
            "path": scenario.source_path,
            "sha256": scenario.source_sha256,
        },
        "target": target,
        "auth": auth,
        "estimate": estimate,
        "secret_mode": secret_mode,
    }


def write(path: Path, data: dict[str, Any]) -> None:
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
