"""Endpoint construction and request validation for the live console."""

import pytest

from tail_stress.server.app import MODELS, REGIONS, StartRequest, endpoint_for


def test_global_endpoint_has_no_region_prefix():
    """`global` is the odd one out: the host carries no region prefix."""
    url = endpoint_for("global", "proj-1")
    assert url.startswith("https://aiplatform.googleapis.com/")
    assert "/locations/global/endpoints/openapi" in url


def test_regional_endpoint_prefixes_both_host_and_path():
    url = endpoint_for("us-central1", "proj-1")
    assert url.startswith("https://us-central1-aiplatform.googleapis.com/")
    assert "/locations/us-central1/endpoints/openapi" in url


def test_endpoint_never_includes_v1_in_the_path():
    """The base already ends in /endpoints/openapi; callers append
    /chat/completions. A /v1/ segment here produces a 404 that looks like a
    wrong model id."""
    assert not endpoint_for("global", "p").endswith("/v1")
    assert "/v1/chat" not in endpoint_for("global", "p")


def test_no_project_means_no_endpoint():
    assert endpoint_for("global", "") == ""


@pytest.mark.parametrize("region", REGIONS)
def test_every_offered_region_builds_a_url(region):
    assert endpoint_for(region, "p").startswith("https://")


def test_every_vertex_model_names_a_region_we_offer():
    """Only Vertex is region-addressed; Workers AI is not, and claiming a
    region for it would be a lie the UI would then act on."""
    for model in MODELS:
        if model["provider"] != "vertex":
            continue
        assert model["regions"], f"{model['id']} lists no region"
        for region in model["regions"]:
            assert region in REGIONS, f"{model['id']} wants unlisted region {region}"


def test_defaults_are_the_safe_ones():
    req = StartRequest()
    assert req.region == "global"
    assert req.temperature == 0.0
    assert req.request_format == "/chat/completions"


def test_output_token_default_leaves_room_for_thinking():
    """128 was too small: reasoning models spend the whole budget thinking and
    return nothing. Measured on gemini-3.7-flash, 64 failed 28.6% of the time
    and 512 failed never."""
    assert StartRequest().output_tokens >= 512


@pytest.mark.parametrize(
    "field,value",
    [("concurrency", 10_000), ("duration_s", 10_000), ("output_tokens", 99_999), ("temperature", 5.0)],
)
def test_out_of_range_values_are_rejected_by_the_schema(field, value):
    """Caps live in the API, not the form, so a hand-rolled POST cannot exceed them."""
    with pytest.raises(Exception):
        StartRequest(**{field: value})


# --- bring-your-own credentials -------------------------------------------

SENTINEL = "sk-SENTINEL-abcdefghijklmnop"


def test_bearer_mode_requires_a_key():
    from fastapi.testclient import TestClient

    from tail_stress.server.app import app

    client = TestClient(app)
    r = client.post("/api/runs", json={"auth_mode": "bearer", "base_url": "http://x"})
    assert r.status_code == 400
    assert "api_key" in r.text


def test_the_key_never_comes_back_in_the_start_response():
    """The decisive property: a caller-supplied key is accepted and then is not
    visible in anything the server returns."""
    from fastapi.testclient import TestClient

    from tail_stress.server.app import app

    client = TestClient(app)
    r = client.post("/api/runs", json={
        "auth_mode": "bearer", "api_key": SENTINEL,
        "base_url": "http://127.0.0.1:1/v1", "duration_s": 1, "concurrency": 1,
    })
    assert r.status_code == 200
    assert SENTINEL not in r.text
    assert set(r.json()) == {"run_id"}


def test_the_key_never_appears_in_config():
    from fastapi.testclient import TestClient

    from tail_stress.server.app import app

    client = TestClient(app)
    client.post("/api/runs", json={
        "auth_mode": "bearer", "api_key": SENTINEL, "base_url": "http://127.0.0.1:1/v1",
    })
    assert SENTINEL not in TestClient(app).get("/api/config").text


def test_start_request_does_not_repr_the_key():
    """A stray log line or traceback that reprs the request must not leak it."""
    from tail_stress.server.app import StartRequest

    req = StartRequest(auth_mode="bearer", api_key=SENTINEL, base_url="http://x")
    assert SENTINEL not in repr(req)


def test_scrub_removes_a_secret_from_error_text():
    from tail_stress.server.scrub import REDACTED, scrub

    text = f"connect failed for https://x/?key={SENTINEL}"
    assert SENTINEL not in scrub(text, {SENTINEL})
    assert REDACTED in scrub(text, {SENTINEL})


def test_scrub_ignores_short_strings():
    """A two-character 'secret' would mangle unrelated text."""
    from tail_stress.server.scrub import scrub

    assert scrub("a perfectly normal message", {"a"}) == "a perfectly normal message"


# --- provider routing ------------------------------------------------------


def test_cloudflare_endpoint_shape():
    from tail_stress.server.app import cloudflare_endpoint

    url = cloudflare_endpoint("acct-1")
    assert url == "https://api.cloudflare.com/client/v4/accounts/acct-1/ai/v1"


def test_cloudflare_requires_an_account_id():
    from fastapi.testclient import TestClient

    from tail_stress.server.app import app

    r = TestClient(app).post("/api/runs", json={"provider": "cloudflare", "model": "@cf/x"})
    assert r.status_code == 400
    assert "account_id" in r.text


def test_openai_compatible_requires_an_explicit_base_url():
    from fastapi.testclient import TestClient

    from tail_stress.server.app import app

    r = TestClient(app).post("/api/runs", json={"provider": "openai_compatible"})
    assert r.status_code == 400
    assert "base_url" in r.text


def test_every_model_declares_a_provider():
    from tail_stress.server.app import MODELS

    for m in MODELS:
        assert m.get("provider") in {"vertex", "cloudflare", "openai_compatible", "anthropic_vertex"}, m


def test_cloudflare_models_declare_no_region():
    """Workers AI is not region-addressed; offering a region would be a lie."""
    from tail_stress.server.app import MODELS

    for m in MODELS:
        if m["provider"] == "cloudflare":
            assert m["regions"] == []


def test_unconsumed_runs_are_reaped_so_a_credential_cannot_linger():
    """A run created but never streamed would otherwise hold its key forever."""
    from tail_stress.server import app as mod

    mod._runs.clear()
    mod._runs["stale"] = {"created": 0.0, "consumed": False, "params": None}
    mod._runs["fresh"] = {"created": 10_000.0, "consumed": False, "params": None}
    mod._runs["live"] = {"created": 0.0, "consumed": True, "params": None}

    reaped = mod._reap(now=10_000.0)
    assert reaped == 1
    assert "stale" not in mod._runs
    assert "fresh" in mod._runs
    # A consumed run is owned by its open stream, not by the reaper.
    assert "live" in mod._runs
    mod._runs.clear()


def test_too_many_pending_runs_is_refused():
    from fastapi.testclient import TestClient

    from tail_stress.server import app as mod

    import time as _time

    mod._runs.clear()
    # Freshly created, so the reaper leaves them and the cap is what bites.
    # (monotonic() is seconds since boot, so a fixed literal would read as ancient.)
    now = _time.monotonic()
    for i in range(mod.MAX_PENDING_RUNS):
        mod._runs[f"r{i}"] = {"created": now, "consumed": False, "params": None}
    r = TestClient(mod.app).post("/api/runs", json={"base_url": "http://x", "duration_s": 1})
    assert r.status_code == 429
    mod._runs.clear()


def test_cloudflare_model_ids_are_namespaced():
    """Workers AI ids are @cf/<vendor>/<model>; a bare id fails with a 404 that
    reads like an auth problem."""
    from tail_stress.server.app import MODELS

    for m in MODELS:
        if m["provider"] == "cloudflare":
            assert m["id"].startswith("@cf/"), m["id"]


def test_some_cloudflare_models_are_also_on_vertex():
    """The overlap is the point: it is what makes a same-model, two-provider
    tail comparison possible rather than a vendor-vs-vendor apples/oranges."""
    from tail_stress.server.app import MODELS

    def stem(mid: str) -> str:
        return mid.split("/")[-1].removesuffix("-maas").removesuffix("-it").removesuffix("-instruct")

    vertex = {stem(m["id"]) for m in MODELS if m["provider"] == "vertex"}
    cloud = {stem(m["id"]) for m in MODELS if m["provider"] == "cloudflare"}
    assert vertex & cloud, "no model is served by both providers"


def test_anthropic_on_vertex_uses_the_publisher_path_not_the_openapi_route():
    """Claude is a publisher model; /endpoints/openapi does not serve it."""
    from tail_stress.server.app import anthropic_vertex_endpoint

    url = anthropic_vertex_endpoint("us-central1", "claude-sonnet-5", "proj")
    assert url.endswith("/publishers/anthropic/models/claude-sonnet-5:streamRawPredict")
    assert "endpoints/openapi" not in url


def test_anthropic_vertex_models_declare_their_region():
    from tail_stress.server.app import MODELS, REGIONS

    arms = [m for m in MODELS if m["provider"] == "anthropic_vertex"]
    assert arms
    for m in arms:
        assert m["regions"] and all(r in REGIONS for r in m["regions"])


# --- settings supplied by the UI ---------------------------------------------


def test_project_id_from_the_request_builds_the_vertex_url():
    from tail_stress.server.app import StartRequest, _prepare

    params, _ = _prepare(StartRequest(project_id="my-proj-123", auth_mode="none"))
    assert "/projects/my-proj-123/locations/global/" in params.base_url


def test_project_id_from_the_request_builds_the_claude_url():
    from tail_stress.server.app import StartRequest, _prepare

    params, _ = _prepare(StartRequest(
        provider="anthropic_vertex", model="claude-haiku-4-5", region="us-east5",
        project_id="my-proj-123", auth_mode="none",
    ))
    assert "/projects/my-proj-123/locations/us-east5/" in params.base_url


@pytest.mark.parametrize("bad", ["a/../b", "UPPER-case1", "x", "proj-1/../../evil", "-leading-hyphen"])
def test_a_malformed_project_id_is_refused(bad):
    from fastapi.testclient import TestClient

    from tail_stress.server.app import app

    r = TestClient(app).post("/api/runs", json={"project_id": bad, "auth_mode": "none"})
    assert r.status_code == 400
    assert "project id" in r.text


def test_a_malformed_cloudflare_account_is_refused():
    from fastapi.testclient import TestClient

    from tail_stress.server.app import app

    r = TestClient(app).post("/api/runs", json={
        "provider": "cloudflare", "model": "@cf/x", "account_id": "a/../b", "auth_mode": "none",
    })
    assert r.status_code == 400


def test_adc_never_sends_a_google_token_to_a_non_google_host():
    from tail_stress.server.app import StartRequest, _prepare, _tokens
    from tail_stress.server.auth import NoAuthProvider

    _, provider = _prepare(StartRequest(auth_mode="adc", base_url="http://127.0.0.1:8010"))
    assert isinstance(provider, NoAuthProvider)
    _, provider = _prepare(StartRequest(auth_mode="adc", project_id="my-proj-123"))
    assert provider is _tokens
