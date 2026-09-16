"""Per-provider request and response shapes.

The B1 defect this guards against is silent: flatten Anthropic content to a
string and the cache marker vanishes, leaving the arm fully uncached while
looking configured. These tests are the standing assertion that it cannot
return.
"""

import json

import pytest

from tail_stress.server.wire import (
    Usage, anthropic_body, auth_headers, openai_body, parse_anthropic_chunk,
    parse_chunk, parse_openai_chunk, vertex_anthropic_body,
)


# --- B1: the marker must reach the wire -----------------------------------


def test_anthropic_system_is_a_block_list_not_a_string():
    """A flattened string is how cache_control gets silently dropped."""
    body = anthropic_body("m", "PREFIX", "tail", 256)
    assert isinstance(body["system"], list)
    assert body["system"][0]["type"] == "text"


def test_cache_control_is_present_on_the_shared_prefix():
    body = anthropic_body("m", "PREFIX", "tail", 256, cache=True)
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"}


def test_the_breakpoint_is_on_the_prefix_never_on_the_varying_tail():
    """A marker after the tail writes a new entry per request and reads none —
    indistinguishable from 'caching does not help' while meaning the opposite."""
    body = anthropic_body("m", "PREFIX", "tail", 256, cache=True)
    assert "cache_control" in body["system"][0]
    user = body["messages"][0]
    assert "cache_control" not in json.dumps(user)


def test_a_one_hour_ttl_is_requested_explicitly():
    assert anthropic_body("m", "p", "t", 8, ttl="1h")["system"][0]["cache_control"]["ttl"] == "1h"


def test_the_default_ttl_is_left_implicit():
    """5m is the provider default; sending it explicitly is noise."""
    assert "ttl" not in anthropic_body("m", "p", "t", 8, ttl="5m")["system"][0]["cache_control"]


def test_caching_can_be_turned_off_for_the_control_arm():
    body = anthropic_body("m", "p", "t", 8, cache=False)
    assert "cache_control" not in body["system"][0]


def test_openai_has_no_marker_because_caching_is_implicit():
    body = openai_body("m", "PREFIX", "tail", 256)
    assert "cache_control" not in json.dumps(body)
    # The prefix must still lead, since that is what prefix caching keys on.
    assert body["messages"][0]["role"] == "system"
    assert body["messages"][0]["content"] == "PREFIX"


def test_openai_asks_for_usage_or_cached_tokens_never_arrive():
    assert openai_body("m", "p", "t", 8)["stream_options"] == {"include_usage": True}


def test_vertex_carries_an_api_version_and_no_model_in_the_body():
    """On Vertex the model is in the URL path."""
    body = vertex_anthropic_body("claude-x", "p", "t", 8)
    assert body["anthropic_version"] == "vertex-2023-10-16"
    assert "model" not in body


# --- auth ------------------------------------------------------------------


def test_anthropic_first_party_uses_x_api_key_not_bearer():
    h = auth_headers("anthropic", "secret")
    assert h["x-api-key"] == "secret"
    assert "Authorization" not in h
    assert h["anthropic-version"] == "2023-06-01"


def test_the_same_model_on_vertex_uses_a_google_bearer():
    """Transport decides the header, not the model vendor."""
    h = auth_headers("anthropic", "oauth-token", vertex=True)
    assert h["Authorization"] == "Bearer oauth-token"
    assert "x-api-key" not in h


def test_openai_uses_bearer():
    assert auth_headers("openai", "sk-x")["Authorization"] == "Bearer sk-x"


def test_no_token_yields_no_auth_header():
    assert "Authorization" not in auth_headers("openai", None)


# --- response parsing ------------------------------------------------------


def test_anthropic_text_delta_is_read():
    info = parse_anthropic_chunk(json.dumps(
        {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "hi"}}))
    assert info.text == "hi"
    assert not info.is_reasoning


def test_anthropic_thinking_delta_counts_as_a_token_but_is_marked():
    info = parse_anthropic_chunk(json.dumps(
        {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "hmm"}}))
    assert info.text == "hmm"
    assert info.is_reasoning


def test_cache_read_is_only_reported_on_message_start():
    """Miss this event and a cache hit is invisible — the exact gap that forces
    guessing hit rate from latency."""
    info = parse_anthropic_chunk(json.dumps({
        "type": "message_start",
        "message": {"usage": {"input_tokens": 12, "cache_read_input_tokens": 900,
                              "cache_creation_input_tokens": 30}}}))
    assert info.usage["cache_read"] == 900
    assert info.usage["cache_write"] == 30


def test_an_sse_framed_error_is_a_failure_not_an_empty_response():
    """Reporting it as zero tokens would make an API error look like a fast
    success — the same shape as defect B3."""
    info = parse_anthropic_chunk(json.dumps(
        {"type": "error", "error": {"type": "overloaded_error"}}))
    assert info.finish_reason == "error:overloaded_error"
    assert info.text == ""


def test_message_stop_ends_the_stream():
    assert parse_anthropic_chunk(json.dumps({"type": "message_stop"})).done


def test_openai_cached_tokens_are_read_from_prompt_details():
    info = parse_openai_chunk(json.dumps({
        "choices": [{}], "usage": {"prompt_tokens": 1000, "completion_tokens": 20,
                                   "prompt_tokens_details": {"cached_tokens": 896}}}))
    assert info.usage["cache_read"] == 896


def test_done_sentinel_and_junk_are_both_survivable():
    assert parse_chunk("openai", "[DONE]").done
    assert parse_chunk("openai", "not json").text == ""
    assert parse_chunk("anthropic", "").text == ""


# --- hit-rate arithmetic ---------------------------------------------------


def test_hit_rate_is_read_over_the_whole_prompt_cost():
    u = Usage(input_tokens=100, cache_read=900, cache_write=0)
    assert u.hit_rate == 0.9


def test_hit_rate_is_null_with_no_usage_not_zero():
    """Absence of data is not a 0% hit rate and must not average as one."""
    assert Usage().hit_rate is None


def test_a_cache_write_counts_against_the_hit_rate():
    """The first request of a prefix pays the write and hits nothing."""
    u = Usage(input_tokens=0, cache_read=0, cache_write=1000)
    assert u.hit_rate == 0.0


def test_usage_merges_across_frames_without_double_counting():
    """Anthropic reports input on message_start and output on message_delta."""
    u = Usage()
    u.merge({"input_tokens": 10, "cache_read": 900})
    u.merge({"output_tokens": 50})
    assert (u.input_tokens, u.cache_read, u.output_tokens) == (10, 900, 50)
