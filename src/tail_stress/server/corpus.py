"""Segmented prompts, so prefix reuse is a controllable variable.

A prompt sent as one blob makes caching an accident: you cannot say which part
was meant to be reused, and you cannot move the reuse boundary. Here a prompt is
an ordered list of segments —

    [ tools ][ stable_system ][ org_context ][ session_context ][ turn_tail ]

— with a cache breakpoint placed after the last *shared* segment. That placement
is the whole game. A breakpoint after the varying tail writes a new cache entry
on every request and reads none, which looks exactly like "caching does not help
on this workload" while actually meaning "caching was never exercised".

**No external corpus service.** Prompts are either generated at a requested size
or loaded from a JSONL file the caller controls. A benchmarking tool that needs
an observability vendor to produce a prompt is a tool nobody else can run.

Token counts are estimates unless supplied. The estimate is a documented
heuristic, not a tokenizer, and every count carries whether it was measured or
estimated — because a cache minimum of 4096 tokens is a threshold you either
clear or do not, and guessing wrong is silent.
"""

import hashlib
import json
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Literal

# Rough average across English prose and structured prompts. Good enough to size
# a corpus, never good enough to assert a cache minimum is cleared — hence
# `counted` on every Segment.
CHARS_PER_TOKEN = 4

SegmentName = Literal["tools", "stable_system", "org_context", "session_context", "turn_tail"]

# The segments that can be shared between requests, in order. Anything after the
# last of these varies per request and cannot be cached.
CACHEABLE = ("tools", "stable_system", "org_context")


@dataclass(frozen=True)
class Segment:
    name: SegmentName
    text: str
    tokens: int
    counted: bool = False  # True when measured by a tokenizer, not estimated

    @property
    def cacheable(self) -> bool:
        return self.name in CACHEABLE


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // CHARS_PER_TOKEN)


def filler(tokens: int, seed: str) -> str:
    """Deterministic text of approximately the requested token count.

    Deterministic because a cache key must be reproducible: the same prefix id
    has to yield byte-identical text across requests and across runs, or reuse
    measures nothing.
    """
    rng = random.Random(seed)
    words = [
        "system", "context", "document", "reference", "section", "policy",
        "procedure", "example", "constraint", "response", "format", "instruction",
    ]
    out: list[str] = []
    while len(" ".join(out)) < tokens * CHARS_PER_TOKEN:
        out.append(rng.choice(words))
    return " ".join(out)


@dataclass
class PromptSpec:
    """One corpus item, segmented."""

    id: str
    family: str
    segments: list[Segment] = field(default_factory=list)

    @property
    def cacheable_prefix(self) -> str:
        return "".join(s.text for s in self.segments if s.cacheable)

    @property
    def varying_tail(self) -> str:
        return "".join(s.text for s in self.segments if not s.cacheable)

    @property
    def prefix_tokens(self) -> int:
        return sum(s.tokens for s in self.segments if s.cacheable)

    @property
    def total_tokens(self) -> int:
        return sum(s.tokens for s in self.segments)

    @property
    def counts_measured(self) -> bool:
        return all(s.counted for s in self.segments)

    def text(self) -> str:
        return self.cacheable_prefix + self.varying_tail

    def prefix_hash(self) -> str:
        return hashlib.sha256(self.cacheable_prefix.encode()).hexdigest()[:12]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "family": self.family,
            "prefix_tokens": self.prefix_tokens, "total_tokens": self.total_tokens,
            "counts_measured": self.counts_measured, "prefix_hash": self.prefix_hash(),
            "segments": [
                {"name": s.name, "tokens": s.tokens, "counted": s.counted, "text": s.text}
                for s in self.segments
            ],
        }


# Size presets. Named after prompt *shape*, not any particular product: a small
# classification prompt behaves differently from a retrieval-heavy answer prompt
# regardless of whose product it belongs to.
FAMILIES: dict[str, dict[str, int]] = {
    # tiny system, short turn — often below a provider's cacheable minimum
    "classify":  {"stable_system": 400,  "org_context": 0,    "session_context": 0,   "turn_tail": 80},
    # mid-size structured prompt
    "route":     {"stable_system": 1200, "org_context": 400,  "session_context": 0,   "turn_tail": 200},
    # large retrieved prefix — where caching matters most
    "retrieval": {"stable_system": 1500, "org_context": 6000, "session_context": 0,   "turn_tail": 300},
    # retrieval plus a growing conversation tail
    "multiturn": {"stable_system": 1500, "org_context": 6000, "session_context": 1200, "turn_tail": 600},
}


def build(family: str, prefix_id: str, tail_seed: str | None = None) -> PromptSpec:
    """Generate one corpus item.

    The cacheable segments are keyed on `prefix_id`, so two requests sharing a
    prefix id get byte-identical prefixes and can hit the same cache entry. The
    tail is keyed separately and always varies, because a real user turn does.
    """
    if family not in FAMILIES:
        raise ValueError(f"unknown family {family!r}; expected one of {sorted(FAMILIES)}")
    sizes = FAMILIES[family]
    segments: list[Segment] = []
    for name, tokens in sizes.items():
        if tokens <= 0:
            continue
        seed = f"{family}:{prefix_id}:{name}" if name in CACHEABLE else f"{family}:{tail_seed}:{name}"
        text = filler(tokens, seed)
        segments.append(Segment(name=name, text=text, tokens=estimate_tokens(text)))
    return PromptSpec(id=f"{family}-{prefix_id}", family=family, segments=segments)


def load_jsonl(path: str | Path) -> list[PromptSpec]:
    """Load a caller-supplied corpus.

    One JSON object per line: {"id", "family", "segments": [{"name","text","tokens"?}]}.
    Supplied token counts are trusted and marked measured; absent ones are
    estimated and marked as such.
    """
    specs: list[PromptSpec] = []
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        raw = json.loads(line)
        segments = []
        for s in raw.get("segments", []):
            text = s.get("text", "")
            has_count = "tokens" in s
            segments.append(Segment(
                name=s["name"], text=text,
                tokens=int(s["tokens"]) if has_count else estimate_tokens(text),
                counted=has_count,
            ))
        specs.append(PromptSpec(id=raw["id"], family=raw.get("family", "custom"), segments=segments))
    return specs


def below_cache_minimum(spec: PromptSpec, minimum: int) -> bool:
    """Whether a prompt's cacheable prefix is too small for the provider to cache.

    Providers set a floor (commonly 512–4096 tokens). A prompt below it simply
    never caches, and reporting that as "caching did not help" would be wrong —
    it is a property of the prompt, and it is a finding in its own right.
    """
    return spec.prefix_tokens < minimum


def corpus_manifest(specs: list[PromptSpec]) -> dict[str, Any]:
    """What a corpus is, recorded alongside results so a run is reproducible."""
    joined = "".join(sorted(s.prefix_hash() for s in specs))
    return {
        "items": len(specs),
        "families": sorted({s.family for s in specs}),
        "snapshot_id": hashlib.sha256(joined.encode()).hexdigest()[:16],
        "all_counts_measured": all(s.counts_measured for s in specs),
        "prefix_tokens": {
            "min": min((s.prefix_tokens for s in specs), default=0),
            "max": max((s.prefix_tokens for s in specs), default=0),
        },
    }
