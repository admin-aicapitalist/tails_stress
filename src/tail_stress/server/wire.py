"""Per-provider request and response shapes.

The driver was hardcoded to OpenAI chat-completions in both directions, which
made Anthropic unmeasurable rather than merely unsupported: its `/v1/messages`
endpoint returns `event:`-typed SSE whose frames an OpenAI parser reads as zero
tokens, so a perfectly good response is recorded as an empty stream.

Two provider differences matter beyond syntax:

**Caching is explicit on Anthropic and implicit on OpenAI.** Anthropic needs a
`cache_control` breakpoint on the last block of the shared prefix, sent as a
*block list*; flatten the content to a string and the marker is silently
dropped, leaving the arm 100% uncached while looking configured. OpenAI caches
prefixes automatically with no marker, so the only control is prompt
construction. An implementation that ignores this measures one provider cached
and the other not, and calls the difference a provider difference.

**Usage lives in different places.** Anthropic reports `cache_read_input_tokens`
and `cache_creation_input_tokens` on `message_start` and totals on
`message_delta`; OpenAI reports `prompt_tokens_details.cached_tokens` in a final
usage chunk that only arrives if asked for. Without these a cache hit can only
be inferred from latency, which is exactly the guess this is meant to replace.
"""

import json
from dataclasses import dataclass, field
from typing import Any, Literal

Provider = Literal["openai", "anthropic"]


def vertex_anthropic_url(project_id: str, region: str, model: str) -> str:
    """Claude on Vertex is a publisher model, not an OpenAI-compatible route.

    The model lives in the URL path and `:streamRawPredict` is the streaming
    verb — the `/endpoints/openapi` route that serves Gemini and MaaS models
    does not serve Anthropic at all.
    """
    host = "aiplatform.googleapis.com" if region == "global" else f"{region}-aiplatform.googleapis.com"
    return (f"https://{host}/v1/projects/{project_id}/locations/{region}"
            f"/publishers/anthropic/models/{model}:streamRawPredict")


@dataclass
class ChunkInfo:
    """What one SSE frame contributed."""

    text: str = ""
    is_reasoning: bool = False
    finish_reason: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    done: bool = False


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_write: int = 0

    @property
    def hit_rate(self) -> float | None:
        """Read tokens over everything the prompt cost.

        None rather than 0.0 when nothing was reported: absence of usage data is
        not a 0% hit rate, and averaging it as one would understate caching.
        """
        total = self.cache_read + self.cache_write + self.input_tokens
        return (self.cache_read / total) if total else None

    def merge(self, other: dict[str, Any]) -> None:
        for key in ("input_tokens", "output_tokens", "cache_read", "cache_write"):
            if other.get(key):
                setattr(self, key, max(getattr(self, key), int(other[key])))


# --------------------------------------------------------------------------
# request bodies
# --------------------------------------------------------------------------


def openai_body(model: str, prefix: str, tail: str, max_tokens: int,
                temperature: float = 0.0) -> dict[str, Any]:
    """OpenAI caches prefixes automatically; there is no marker to place.

    The prefix goes in a system message so the cacheable part leads, which is
    what prefix caching keys on.
    """
    return {
        "model": model,
        "messages": [
            {"role": "system", "content": prefix},
            {"role": "user", "content": tail},
        ],
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": True,
        # Without this the final usage chunk never arrives and cached_tokens is
        # simply absent.
        "stream_options": {"include_usage": True},
    }


def anthropic_body(model: str, prefix: str, tail: str, max_tokens: int,
                   temperature: float = 0.0, cache: bool = True,
                   ttl: str = "5m", include_model: bool = True) -> dict[str, Any]:
    """Anthropic needs the breakpoint on the last block of the *shared* prefix.

    Sent as a block list, never a flattened string. A marker placed after the
    varying tail would write a new entry per request and read none.
    """
    system: list[dict[str, Any]] = [{"type": "text", "text": prefix}]
    if cache:
        control: dict[str, Any] = {"type": "ephemeral"}
        if ttl and ttl != "5m":
            control["ttl"] = ttl
        system[0]["cache_control"] = control

    body: dict[str, Any] = {
        "system": system,
        "messages": [{"role": "user", "content": tail}],
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": True,
    }
    if include_model:
        body["model"] = model
    return body


def vertex_anthropic_body(model: str, prefix: str, tail: str, max_tokens: int,
                          temperature: float = 0.0, cache: bool = True,
                          ttl: str = "5m") -> dict[str, Any]:
    """Anthropic-on-Vertex: same shape, but the model is in the URL path and the
    body carries an API version instead."""
    body = anthropic_body(model, prefix, tail, max_tokens, temperature, cache, ttl,
                          include_model=False)
    body["anthropic_version"] = "vertex-2023-10-16"
    return body


def build_body(provider: Provider, **kwargs: Any) -> dict[str, Any]:
    return anthropic_body(**kwargs) if provider == "anthropic" else openai_body(
        **{k: v for k, v in kwargs.items() if k not in ("cache", "ttl", "include_model")}
    )


# --------------------------------------------------------------------------
# auth
# --------------------------------------------------------------------------


def auth_headers(provider: Provider, token: str | None, *, vertex: bool = False,
                 beta: str | None = None) -> dict[str, str]:
    """Anthropic's first-party API uses x-api-key, not Bearer.

    On Vertex the same model authenticates with a Google OAuth bearer instead,
    so the transport decides the header, not the model vendor.
    """
    headers = {"Content-Type": "application/json"}
    if not token:
        return headers
    if provider == "anthropic" and not vertex:
        headers["x-api-key"] = token
        headers["anthropic-version"] = "2023-06-01"
        if beta:
            headers["anthropic-beta"] = beta
    else:
        headers["Authorization"] = f"Bearer {token}"
    return headers


# --------------------------------------------------------------------------
# response parsing
# --------------------------------------------------------------------------


def parse_openai_chunk(payload: str) -> ChunkInfo:
    if payload == "[DONE]":
        return ChunkInfo(done=True)
    try:
        chunk = json.loads(payload)
    except ValueError:
        return ChunkInfo()

    info = ChunkInfo()
    choice = (chunk.get("choices") or [{}])[0]
    delta = choice.get("delta") or {}
    if choice.get("finish_reason"):
        info.finish_reason = choice["finish_reason"]
    if delta.get("content"):
        info.text = delta["content"]
    elif delta.get("reasoning_content"):
        info.text = delta["reasoning_content"]
        info.is_reasoning = True

    usage = chunk.get("usage") or {}
    if usage:
        details = usage.get("prompt_tokens_details") or {}
        info.usage = {
            "input_tokens": usage.get("prompt_tokens") or 0,
            "output_tokens": usage.get("completion_tokens") or 0,
            "cache_read": details.get("cached_tokens") or 0,
        }
    return info


def parse_anthropic_chunk(payload: str, event: str | None = None) -> ChunkInfo:
    """Anthropic's SSE is event-typed; the event name decides the meaning.

    `message_start` carries the input/cache token counts — the only place the
    cache read is reported — and is easy to skip if you only look for text.
    """
    if payload == "[DONE]":
        return ChunkInfo(done=True)
    try:
        chunk = json.loads(payload)
    except ValueError:
        return ChunkInfo()

    kind = chunk.get("type") or event or ""
    info = ChunkInfo()

    if kind == "content_block_delta":
        delta = chunk.get("delta") or {}
        if delta.get("type") == "thinking_delta":
            info.text = delta.get("thinking") or ""
            info.is_reasoning = True
        else:
            info.text = delta.get("text") or ""
    elif kind == "message_start":
        usage = ((chunk.get("message") or {}).get("usage")) or {}
        info.usage = {
            "input_tokens": usage.get("input_tokens") or 0,
            "output_tokens": usage.get("output_tokens") or 0,
            "cache_read": usage.get("cache_read_input_tokens") or 0,
            "cache_write": usage.get("cache_creation_input_tokens") or 0,
        }
    elif kind == "message_delta":
        usage = chunk.get("usage") or {}
        info.usage = {"output_tokens": usage.get("output_tokens") or 0}
        info.finish_reason = (chunk.get("delta") or {}).get("stop_reason")
    elif kind == "message_stop":
        info.done = True
    elif kind == "error":
        # An SSE-framed error is a failure, not an empty response. Reporting it
        # as zero tokens would make an API error look like a fast success.
        err = chunk.get("error") or {}
        info.finish_reason = f"error:{err.get('type', 'unknown')}"
    return info


def parse_chunk(provider: Provider, payload: str, event: str | None = None) -> ChunkInfo:
    return (parse_anthropic_chunk(payload, event) if provider == "anthropic"
            else parse_openai_chunk(payload))
