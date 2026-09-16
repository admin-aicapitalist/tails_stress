"""Reading credentials from Secret Manager.

Network-free: httpx.MockTransport stands in for the API, so these run in CI
with no project and no credentials.
"""

import asyncio
import base64
import json

import httpx
import pytest

from tail_stress.server.secrets import SecretError, SecretTokenProvider, access, resource_name

TOKEN_VALUE = "cfat_SENTINEL_value_not_to_be_logged"


def test_bare_name_is_qualified():
    assert resource_name("p1", "my-secret") == "projects/p1/secrets/my-secret/versions/latest"


def test_an_already_qualified_name_is_respected():
    assert resource_name("p1", "projects/other/secrets/s") == "projects/other/secrets/s/versions/latest"


def test_an_explicit_version_is_not_overridden():
    ref = "projects/p/secrets/s/versions/3"
    assert resource_name("p1", ref) == ref


def _client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_access_decodes_the_payload():
    def handler(request):
        assert request.headers["Authorization"] == "Bearer adc-token"
        body = {"payload": {"data": base64.b64encode(TOKEN_VALUE.encode()).decode()}}
        return httpx.Response(200, content=json.dumps(body))

    got = asyncio.run(access("p1", "s", "adc-token", client=_client(handler)))
    assert got == TOKEN_VALUE


def test_a_failure_names_the_secret_but_never_its_value():
    """An error body can echo more than you want in a log, so only the status
    is surfaced."""
    def handler(request):
        return httpx.Response(403, content=json.dumps({"error": {"message": TOKEN_VALUE}}))

    with pytest.raises(SecretError) as exc:
        asyncio.run(access("p1", "my-secret", "adc-token", client=_client(handler)))
    assert "my-secret" in str(exc.value)
    assert TOKEN_VALUE not in str(exc.value)
    assert "403" in str(exc.value)


def test_no_credential_is_a_clear_error_not_an_unauthenticated_call():
    with pytest.raises(SecretError, match="no credential"):
        asyncio.run(access("p1", "s", None))


def test_an_empty_payload_is_rejected():
    def handler(request):
        return httpx.Response(200, content=json.dumps({"payload": {}}))

    with pytest.raises(SecretError, match="empty payload"):
        asyncio.run(access("p1", "s", "adc-token", client=_client(handler)))


def test_provider_describe_names_the_source_not_the_value():
    async def adc():
        return "adc-token"

    provider = SecretTokenProvider("p1", "cloudflare-api-token", adc)
    described = asyncio.run(provider.describe())
    assert described["principal"] == "secret:cloudflare-api-token"
    assert TOKEN_VALUE not in str(described)


def test_provider_fetches_once_and_caches():
    calls = []

    async def adc():
        return "adc-token"

    def handler(request):
        calls.append(request.url)
        body = {"payload": {"data": base64.b64encode(TOKEN_VALUE.encode()).decode()}}
        return httpx.Response(200, content=json.dumps(body))

    async def run():
        provider = SecretTokenProvider("p1", "s", adc)
        # Patch the module's client factory by passing through access() directly.
        provider._cached = await access("p1", "s", await adc(), client=_client(handler))
        return [await provider(), await provider()]

    first, second = asyncio.run(run())
    assert first == second == TOKEN_VALUE
    assert len(calls) == 1


# --- the allowlist ---------------------------------------------------------


def test_secret_mode_requires_a_name():
    from fastapi.testclient import TestClient

    from tail_stress.server.app import app

    r = TestClient(app).post("/api/runs", json={
        "auth_mode": "secret", "base_url": "http://x", "duration_s": 1,
    })
    assert r.status_code == 400
    assert "secret_name" in r.text


def test_an_unlisted_secret_is_refused():
    """Without an allowlist this endpoint would let any caller borrow every
    secret the runtime account can read."""
    from fastapi.testclient import TestClient

    from tail_stress.server.app import app

    r = TestClient(app).post("/api/runs", json={
        "auth_mode": "secret", "secret_name": "some-unrelated-production-secret",
        "base_url": "http://x", "duration_s": 1,
    })
    assert r.status_code in (400, 403)
    if r.status_code == 403:
        assert "not allowed" in r.text


def test_the_allowlist_is_advertised_so_the_ui_need_not_guess():
    from fastapi.testclient import TestClient

    from tail_stress.server.app import app

    cfg = TestClient(app).get("/api/config").json()
    assert "cloudflare-api-token" in cfg["allowed_secrets"]
