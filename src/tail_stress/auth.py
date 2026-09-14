"""Minting bearer tokens, and admitting when they will expire mid-run.

GuideLLM reads `api_key` once at process start and cannot rotate it (upstream
issue #1104). A GCP access token lasts about an hour. Those two facts together
mean a long sweep against a Google endpoint will 401 partway through, and the
only honest responses are: mint as late as possible, refuse to start a run that
cannot finish, or split the run into shorter processes. All three are
implemented — see `duration.check_token_budget` and `runner`.
"""

import json
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo?access_token="

CommandRunner = Callable[[list[str]], subprocess.CompletedProcess]


class AuthError(RuntimeError):
    """Token acquisition failed, with the remedy in the message."""


@dataclass(frozen=True)
class Token:
    value: str
    expires_at: float | None
    source: str
    expiry_source: str  # probed | assumed | unknown

    def remaining_s(self, now: float | None = None) -> float:
        if self.expires_at is None:
            return float("inf")
        return self.expires_at - (time.time() if now is None else now)

    def describe(self) -> dict:
        """Redacted — safe for provenance."""
        return {
            "source": self.source,
            "expiry_source": self.expiry_source,
            "expires_at": self.expires_at,
            "remaining_s_at_capture": round(self.remaining_s(), 1),
        }


class TokenProvider(Protocol):
    def token(self, *, force_refresh: bool = False) -> Token | None: ...
    def describe(self) -> dict: ...


def _default_runner(argv: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)


class NoneProvider:
    """Unauthenticated targets: the mock server, a bare local vLLM."""

    def token(self, *, force_refresh: bool = False) -> Token | None:
        return None

    def describe(self) -> dict:
        return {"provider": "none"}


class EnvProvider:
    def __init__(self, env_var: str, env: dict[str, str] | None = None):
        self._var = env_var
        self._env = env

    def token(self, *, force_refresh: bool = False) -> Token | None:
        import os

        env = os.environ if self._env is None else self._env
        value = env.get(self._var)
        if not value:
            raise AuthError(f"auth.env_var is {self._var!r} but that variable is unset or empty")
        # A static key has no discoverable expiry; treat it as non-expiring
        # rather than inventing a deadline the budget check would enforce.
        return Token(value=value, expires_at=None, source=f"env:{self._var}", expiry_source="unknown")

    def describe(self) -> dict:
        return {"provider": "env", "env_var": self._var}


class GcloudProvider:
    """`gcloud auth print-access-token`, with a best-effort real expiry.

    print-access-token prints the token and nothing else — no TTL — so the
    expiry is either probed from Google's tokeninfo endpoint or assumed. Which
    one happened is recorded, because a budget check resting on a guess should
    say so.
    """

    def __init__(
        self,
        *,
        gcloud_args: list[str] | None = None,
        assumed_ttl_s: int = 3300,
        probe_expiry: bool = True,
        refresh_margin_s: int = 300,
        runner: CommandRunner | None = None,
        urlopen: Callable[[str], object] | None = None,
    ):
        self._args = list(gcloud_args or [])
        self._assumed_ttl_s = assumed_ttl_s
        self._probe = probe_expiry
        self._margin = refresh_margin_s
        self._runner = runner or _default_runner
        self._urlopen = urlopen or (lambda url: urllib.request.urlopen(url, timeout=10))
        self._cached: Token | None = None

    def token(self, *, force_refresh: bool = False) -> Token:
        cached = self._cached
        if not force_refresh and cached is not None and cached.remaining_s() > self._margin:
            return cached

        argv = ["gcloud", "auth", "print-access-token", *self._args]
        try:
            proc = self._runner(argv)
        except FileNotFoundError as exc:
            raise AuthError(
                "gcloud not found on PATH. Install the Google Cloud SDK, or set "
                "auth.provider: env and supply a token yourself."
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise AuthError("`gcloud auth print-access-token` timed out after 30s") from exc

        if proc.returncode != 0:
            raise AuthError(
                "`gcloud auth print-access-token` failed "
                f"(exit {proc.returncode}). Try `gcloud auth login`.\n{(proc.stderr or '').strip()}"
            )
        value = (proc.stdout or "").strip()
        if not value:
            raise AuthError("`gcloud auth print-access-token` returned an empty token")

        now = time.time()
        expires_in = self._probe_expires_in(value) if self._probe else None
        if expires_in is None:
            token = Token(value, now + self._assumed_ttl_s, "gcloud", "assumed")
        else:
            token = Token(value, now + expires_in, "gcloud", "probed")
        self._cached = token
        return token

    def _probe_expires_in(self, value: str) -> float | None:
        try:
            with self._urlopen(TOKENINFO_URL + value) as resp:  # type: ignore[attr-defined]
                data = json.loads(resp.read().decode())
            return float(data["expires_in"])
        except (urllib.error.URLError, OSError, KeyError, ValueError, TypeError):
            return None

    def principal(self) -> str | None:
        try:
            proc = self._runner(["gcloud", "config", "get-value", "account"])
        except (FileNotFoundError, subprocess.TimeoutExpired):
            return None
        if proc.returncode != 0:
            return None
        account = (proc.stdout or "").strip()
        return account or None

    def describe(self) -> dict:
        return {
            "provider": "gcloud",
            "gcloud_args": self._args,
            "assumed_ttl_s": self._assumed_ttl_s,
            "probe_expiry": self._probe,
            "principal": self.principal(),
        }


def build_provider(auth, env: dict[str, str] | None = None) -> TokenProvider:
    if auth.provider == "none":
        return NoneProvider()
    if auth.provider == "env":
        return EnvProvider(auth.env_var, env=env)
    if auth.provider == "gcloud":
        return GcloudProvider(
            gcloud_args=auth.gcloud_args,
            assumed_ttl_s=auth.assumed_ttl_s,
            probe_expiry=auth.probe_expiry,
        )
    raise AuthError(f"unknown auth provider {auth.provider!r}")
