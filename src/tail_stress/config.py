"""Scenario files: what to benchmark, how hard, and against which SLO.

A scenario is deliberately *not* a passthrough of GuideLLM flags. It is a
reviewable research artifact that `flags.py` compiles down. Two consequences
worth stating, because both were paid for in debugging time elsewhere:

Unknown keys are a hard error. A typo in a research config that silently
defaults is data corruption with a plausible-looking chart attached.

Secrets are never values here. `auth` names a *provider*; the token is minted
at run time and never touches the YAML, the resolved copy, or provenance.
"""

import hashlib
import os
import re
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any, get_args

import yaml

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


class ConfigError(ValueError):
    """Raised with the offending key path spelled out."""


# --------------------------------------------------------------------------
# dataclasses
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Extras:
    body: dict[str, Any] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Target:
    base_url: str
    model: str
    kind: str = "openai_http"
    request_format: str = "/v1/chat/completions"
    stream: bool = True
    verify: bool = True
    timeout_s: int = 120
    # GuideLLM's request_format is a closed enum, but api_routes remaps any of
    # its values onto an arbitrary path relative to the target. That is the
    # only way to reach a route like Vertex's /endpoints/openapi/chat/completions,
    # which has no /v1 segment.
    api_routes: dict[str, str] = field(default_factory=dict)
    # GuideLLM health-checks GET {target}/health before benchmarking. Managed
    # endpoints generally have no such route, and the failure surfaces as a
    # misleading "could not connect to the server". `tail-stress doctor` already
    # proves reachability with a real streaming request, which is the stronger
    # check anyway.
    validate_backend: bool = True
    extras: Extras = field(default_factory=Extras)


@dataclass(frozen=True)
class Auth:
    provider: str = "none"  # none | gcloud | env
    env_var: str | None = None
    gcloud_args: list[str] = field(default_factory=list)
    assumed_ttl_s: int = 3300
    probe_expiry: bool = True
    secret_mode: str = "auto"  # auto | scenario_file | env | argv


@dataclass(frozen=True)
class Data:
    kind: str = "synthetic_text"
    prompt_tokens: int = 256
    output_tokens: int = 256
    source: str | None = None
    path: str | None = None


@dataclass(frozen=True)
class Tokenizer:
    kind: str = "huggingface_auto"
    model: str = "gpt2"


@dataclass(frozen=True)
class Workload:
    data: Data = field(default_factory=Data)
    tokenizer: Tokenizer | None = field(default_factory=Tokenizer)
    seed: int | None = 42


@dataclass(frozen=True)
class Profile:
    kind: str = "sweep"
    # sweep
    sweep_size: int | None = None
    rampup_duration: int | None = None
    # concurrent / constant / poisson — a list means one invocation per entry
    streams: list[int] | None = None
    rate: list[float] | None = None
    max_concurrency: int | None = None


@dataclass(frozen=True)
class Load:
    profile: Profile = field(default_factory=Profile)
    split: str = "auto"  # auto | never | always


@dataclass(frozen=True)
class Constraints:
    max_duration_s: int | None = 60
    max_requests: int | None = None
    # Deliberately defaults to None. On a throttled endpoint (Gemma 4 MaaS
    # returns 429 for roughly half of all requests even at concurrency 1) a
    # max_errors constraint aborts the run before any latency data exists.
    max_errors: int | None = None
    over_saturation: bool = False


@dataclass(frozen=True)
class Slo:
    ttft_ms: float | None = None
    tpot_ms: float | None = None
    e2el_ms: float | None = None
    attainment_target: float = 0.99


@dataclass(frozen=True)
class Budget:
    max_total_tokens: int | None = None


@dataclass(frozen=True)
class Outputs:
    formats: list[str] = field(default_factory=lambda: ["json"])


@dataclass(frozen=True)
class Runtime:
    guidellm_bin: str | None = None
    extra_args: list[str] = field(default_factory=list)
    startup_overhead_s: int = 45
    per_level_overhead_s: int = 5


@dataclass(frozen=True)
class Scenario:
    name: str
    target: Target
    label: str = ""
    auth: Auth = field(default_factory=Auth)
    workload: Workload = field(default_factory=Workload)
    load: Load = field(default_factory=Load)
    constraints: Constraints = field(default_factory=Constraints)
    slo: Slo | None = None
    budget: Budget = field(default_factory=Budget)
    outputs: Outputs = field(default_factory=Outputs)
    runtime: Runtime = field(default_factory=Runtime)
    source_path: str | None = None
    source_sha256: str | None = None


# --------------------------------------------------------------------------
# loading
# --------------------------------------------------------------------------


def expand_env(value: Any, *, env: dict[str, str] | None = None, path: str = "") -> Any:
    """Expand ${VAR} recursively, erroring on anything unset.

    Failing loudly here beats letting the literal string '${GCP_PROJECT_ID}'
    reach an HTTP request and come back as a confusing 404.
    """
    env = os.environ if env is None else env
    if isinstance(value, str):

        def _sub(match: re.Match[str]) -> str:
            name = match.group(1)
            if name not in env:
                raise ConfigError(f"{path}: environment variable ${{{name}}} is not set")
            return env[name]

        return _ENV_PATTERN.sub(_sub, value)
    if isinstance(value, dict):
        return {k: expand_env(v, env=env, path=f"{path}.{k}" if path else k) for k, v in value.items()}
    if isinstance(value, list):
        return [expand_env(v, env=env, path=f"{path}[{i}]") for i, v in enumerate(value)]
    return value


def _build(cls: type, raw: Any, path: str) -> Any:
    """Construct a dataclass from a dict, rejecting unknown keys by path."""
    if raw is None:
        return cls()
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: expected a mapping, got {type(raw).__name__}")

    known = {f.name: f for f in fields(cls)}
    unknown = set(raw) - set(known)
    if unknown:
        allowed = ", ".join(sorted(known))
        got = ", ".join(sorted(unknown))
        raise ConfigError(f"{path}: unknown key(s) {got}. Allowed: {allowed}")

    kwargs: dict[str, Any] = {}
    for key, value in raw.items():
        ftype = known[key].type
        # Nested dataclass fields are declared as the class itself or "X | None".
        nested = _nested_dataclass(ftype)
        if nested is not None:
            kwargs[key] = _build(nested, value, f"{path}.{key}")
        else:
            kwargs[key] = value
    return cls(**kwargs)


_NESTED = {
    "Extras": Extras,
    "Target": Target,
    "Auth": Auth,
    "Data": Data,
    "Tokenizer": Tokenizer,
    "Workload": Workload,
    "Profile": Profile,
    "Load": Load,
    "Constraints": Constraints,
    "Slo": Slo,
    "Budget": Budget,
    "Outputs": Outputs,
    "Runtime": Runtime,
}


def _nested_dataclass(ftype: Any) -> type | None:
    """Resolve a field annotation to a dataclass, if it names one.

    Handles three shapes: the class itself (`data: Data`), an optional union
    (`tokenizer: Tokenizer | None`, whose UnionType has no __name__), and a
    string annotation, so this keeps working whether or not the module is
    evaluated with postponed annotations.
    """
    if isinstance(ftype, str):
        name = ftype.split("|")[0].strip()
        return _NESTED.get(name)
    if is_dataclass(ftype):
        return ftype  # type: ignore[return-value]
    for arg in get_args(ftype):
        if arg is type(None):
            continue
        if is_dataclass(arg):
            return arg  # type: ignore[return-value]
    return None


def load_scenario(path: str | Path, *, env: dict[str, str] | None = None) -> Scenario:
    """Read, expand, validate. Raises ConfigError naming the offending key."""
    path = Path(path)
    text = path.read_text()
    raw = yaml.safe_load(text)
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: top level must be a mapping")

    raw = expand_env(raw, env=env)
    if "name" not in raw:
        raise ConfigError(f"{path}: 'name' is required")
    if "target" not in raw:
        raise ConfigError(f"{path}: 'target' is required")

    scenario = _build(Scenario, raw, path.name)
    scenario = Scenario(
        **{
            **{f.name: getattr(scenario, f.name) for f in fields(Scenario)},
            "source_path": str(path),
            # Hash the on-disk text, pre-expansion: it identifies the scenario
            # as authored, and cannot contain an expanded secret.
            "source_sha256": hashlib.sha256(text.encode()).hexdigest(),
        }
    )
    validate(scenario)
    return scenario


def validate(scenario: Scenario) -> None:
    """Hard errors only. Anything survivable belongs in summary['notes']."""
    t = scenario.target
    if not t.base_url:
        raise ConfigError("target.base_url is required")
    if not t.model:
        raise ConfigError("target.model is required")
    if t.kind != "openai_http":
        raise ConfigError(f"target.kind: only 'openai_http' is supported, got {t.kind!r}")
    allowed_formats = {
        "/v1/completions", "/v1/chat/completions", "/v1/embeddings", "/v1/responses",
        "/v1/audio/transcriptions", "/v1/audio/translations", "/pooling",
    }
    if t.request_format not in allowed_formats:
        raise ConfigError(
            f"target.request_format: GuideLLM accepts only {sorted(allowed_formats)}. "
            f"Got {t.request_format!r}. To reach a non-standard path, keep a valid "
            "request_format and remap it with target.api_routes."
        )

    a = scenario.auth
    if a.provider not in {"none", "gcloud", "env"}:
        raise ConfigError(f"auth.provider: expected none|gcloud|env, got {a.provider!r}")
    if a.provider == "env" and not a.env_var:
        raise ConfigError("auth.provider is 'env' but auth.env_var is unset")
    if a.secret_mode not in {"auto", "scenario_file", "env", "argv"}:
        raise ConfigError(f"auth.secret_mode: expected auto|scenario_file|env|argv, got {a.secret_mode!r}")

    p = scenario.load.profile
    valid = {"sweep", "synchronous", "throughput", "concurrent", "constant", "poisson"}
    if p.kind not in valid:
        raise ConfigError(f"load.profile.kind: expected one of {sorted(valid)}, got {p.kind!r}")
    if p.kind == "concurrent" and not p.streams:
        raise ConfigError("load.profile.kind is 'concurrent' but 'streams' is empty")
    if p.kind in {"constant", "poisson"} and not p.rate:
        raise ConfigError(f"load.profile.kind is {p.kind!r} but 'rate' is empty")
    if scenario.load.split not in {"auto", "never", "always"}:
        raise ConfigError(f"load.split: expected auto|never|always, got {scenario.load.split!r}")

    c = scenario.constraints
    if c.max_duration_s is None and c.max_requests is None:
        raise ConfigError(
            "constraints: set at least one of max_duration_s / max_requests, "
            "otherwise the run has no stopping condition"
        )

    if not t.stream and scenario.slo and scenario.slo.ttft_ms:
        raise ConfigError(
            "slo.ttft_ms is set but target.stream is false — time-to-first-token "
            "is undefined without streaming"
        )

    for fmt in scenario.outputs.formats:
        if fmt not in {"json", "yaml", "csv", "html", "plot"}:
            raise ConfigError(f"outputs.formats: unsupported format {fmt!r}")


def to_dict(obj: Any) -> Any:
    """Dataclass tree -> plain dicts, for YAML/JSON dumping."""
    if is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: to_dict(getattr(obj, f.name)) for f in fields(obj)}
    if isinstance(obj, dict):
        return {k: to_dict(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [to_dict(v) for v in obj]
    return obj
