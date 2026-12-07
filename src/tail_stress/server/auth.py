"""Credentials for the live console.

On Cloud Run this uses Application Default Credentials from the metadata
server, which refreshes on its own. That quietly removes the one-hour ceiling
the CLI has to work around: GuideLLM reads api_key once per process
(guidellm#1104), but this driver asks for a token before every request and gets
a live one, so a long live session never 401s.

Locally it falls back to ADC too, so `gcloud auth application-default login`
is enough to run the console on a laptop.
"""

import asyncio
import time

import google.auth
import google.auth.transport.requests

SCOPE = "https://www.googleapis.com/auth/cloud-platform"
REFRESH_MARGIN_S = 300


class GoogleTokenProvider:
    """Async-friendly ADC token source with a small cache.

    Refresh is blocking, so it runs in a thread; the lock keeps a burst of
    concurrent workers from triggering a stampede of refreshes.
    """

    # How long a failed lookup is remembered by describe(). Without ADC,
    # google.auth.default probes the metadata server and that takes seconds;
    # the UI asks on every page load.
    DESCRIBE_FAILURE_TTL_S = 60

    def __init__(self) -> None:
        self._creds = None
        self._lock = asyncio.Lock()
        self._failed: tuple[float, str] | None = None

    async def __call__(self) -> str | None:
        async with self._lock:
            if self._creds is None:
                self._creds, _ = await asyncio.to_thread(google.auth.default, scopes=[SCOPE])
            if not self._valid():
                await asyncio.to_thread(
                    self._creds.refresh, google.auth.transport.requests.Request()
                )
            return self._creds.token

    def _valid(self) -> bool:
        creds = self._creds
        if creds is None or not creds.token:
            return False
        expiry = getattr(creds, "expiry", None)
        if expiry is None:
            return True
        return expiry.timestamp() - time.time() > REFRESH_MARGIN_S

    async def describe(self) -> dict:
        if self._failed and time.monotonic() - self._failed[0] < self.DESCRIBE_FAILURE_TTL_S:
            return {"ok": False, "error": self._failed[1]}
        try:
            await self()
        except Exception as exc:  # noqa: BLE001 - surfaced to the UI, never fatal
            self._failed = (time.monotonic(), str(exc))
            return {"ok": False, "error": str(exc)}
        self._failed = None
        principal = getattr(self._creds, "service_account_email", None)
        return {"ok": True, "principal": principal or "application-default"}


class NoAuthProvider:
    async def __call__(self) -> str | None:
        return None

    async def describe(self) -> dict:
        return {"ok": True, "principal": None}


class StaticTokenProvider:
    """A credential supplied by the caller for one run.

    Deliberately minimal and deliberately not cached anywhere global: the value
    lives in this object, the object lives in one `_runs` entry, and both are
    dropped when the run's stream closes. `describe()` never returns the token —
    it reports only that a caller-supplied key is in use, which is all the UI
    needs to render.
    """

    def __init__(self, token: str):
        self._token = token

    async def __call__(self) -> str | None:
        return self._token

    async def describe(self) -> dict:
        return {"ok": True, "principal": "caller-supplied key", "source": "request"}
