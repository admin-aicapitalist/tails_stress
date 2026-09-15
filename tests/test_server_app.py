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


def test_every_model_names_a_region_we_offer():
    for model in MODELS:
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
