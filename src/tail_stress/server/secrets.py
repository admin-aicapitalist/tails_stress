"""Reading credentials from GCP Secret Manager.

Deliberately over the REST API with httpx rather than google-cloud-secret-manager:
that library drags in google-cloud-core, protobuf and grpcio (~40MB and a compile
risk on python:3.12-slim) for one GET. `GoogleTokenProvider` already mints the
bearer token the API wants, so this costs no new dependency and the Dockerfile's
hand-maintained pip line stays untouched.

A secret fetched here is held for the life of the run object and nothing else —
the same contract as a key pasted into the browser. Secrets are never logged,
and the fetch failure path deliberately does not echo the response body, which
can contain the resource name and, on some errors, more than you want in a log.
"""

import base64
from typing import Any

import httpx

API = "https://secretmanager.googleapis.com/v1"


class SecretError(RuntimeError):
    """Fetching a secret failed. The message names the secret, never its value."""


def resource_name(project_id: str, name: str, version: str = "latest") -> str:
    """Accept either a bare name or an already-qualified resource path."""
    if name.startswith("projects/"):
        return name if "/versions/" in name else f"{name}/versions/{version}"
    return f"projects/{project_id}/secrets/{name}/versions/{version}"


async def access(
    project_id: str, name: str, token: str | None, *, version: str = "latest",
    client: httpx.AsyncClient | None = None,
) -> str:
    """Return a secret's payload as text."""
    if not token:
        raise SecretError(f"no credential available to read secret {name!r}")
    ref = resource_name(project_id, name, version)
    owned = client is None
    client = client or httpx.AsyncClient(timeout=httpx.Timeout(20.0))
    try:
        resp = await client.get(
            f"{API}/{ref}:access", headers={"Authorization": f"Bearer {token}"}
        )
        if resp.status_code != 200:
            # Status only: a body can echo the resource name and error detail.
            raise SecretError(f"could not read secret {name!r} (HTTP {resp.status_code})")
        payload: dict[str, Any] = resp.json()
        data = (payload.get("payload") or {}).get("data")
        if not data:
            raise SecretError(f"secret {name!r} has an empty payload")
        return base64.b64decode(data).decode()
    except httpx.HTTPError as exc:
        raise SecretError(f"could not read secret {name!r}: {type(exc).__name__}") from exc
    finally:
        if owned:
            await client.aclose()


class SecretTokenProvider:
    """A token provider backed by Secret Manager.

    This is the credential path for unattended runs: a schedule names a secret
    rather than carrying a key, so nothing long-lived travels through a request
    body or a cron definition.
    """

    def __init__(self, project_id: str, name: str, tokens, version: str = "latest"):
        self._project = project_id
        self._name = name
        self._tokens = tokens  # the ADC provider, used to authenticate the fetch
        self._version = version
        self._cached: str | None = None

    async def __call__(self) -> str | None:
        if self._cached is None:
            self._cached = await access(
                self._project, self._name, await self._tokens(), version=self._version
            )
        return self._cached

    async def describe(self) -> dict:
        # Names the source, never the value.
        return {"ok": True, "principal": f"secret:{self._name}", "source": "secret_manager"}
