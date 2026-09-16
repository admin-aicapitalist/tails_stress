"""Segmented prompts and prefix control."""

import json

import pytest

from tail_stress.server.corpus import (
    CACHEABLE, FAMILIES, PromptSpec, Segment, below_cache_minimum, build,
    corpus_manifest, estimate_tokens, filler, load_jsonl,
)


def test_the_same_prefix_id_yields_byte_identical_prefixes():
    """Reuse measures nothing unless the bytes actually match."""
    a, b = build("route", "hot-0"), build("route", "hot-0")
    assert a.cacheable_prefix == b.cacheable_prefix
    assert a.prefix_hash() == b.prefix_hash()


def test_different_prefix_ids_do_not_collide():
    assert build("route", "hot-0").prefix_hash() != build("route", "hot-1").prefix_hash()


def test_the_tail_varies_even_when_the_prefix_is_shared():
    """A real user turn differs; only the prefix is reusable."""
    a = build("route", "hot-0", tail_seed="t1")
    b = build("route", "hot-0", tail_seed="t2")
    assert a.cacheable_prefix == b.cacheable_prefix
    assert a.varying_tail != b.varying_tail


def test_the_tail_is_never_part_of_the_cacheable_prefix():
    spec = build("multiturn", "hot-0")
    assert "turn_tail" not in [s.name for s in spec.segments if s.cacheable]
    assert spec.varying_tail not in spec.cacheable_prefix


@pytest.mark.parametrize("family", sorted(FAMILIES))
def test_every_family_builds_and_is_ordered(family):
    spec = build(family, "hot-0")
    names = [s.name for s in spec.segments]
    assert names == sorted(names, key=lambda n: list(FAMILIES[family]).index(n))
    assert spec.total_tokens > spec.prefix_tokens


def test_an_unknown_family_is_rejected():
    with pytest.raises(ValueError, match="unknown family"):
        build("nope", "hot-0")


def test_small_prompts_fall_below_a_cache_minimum():
    """Not a bug: a prompt under the provider floor simply never caches, and
    reporting that as 'caching did not help' would be wrong."""
    assert below_cache_minimum(build("classify", "hot-0"), 4096)
    assert not below_cache_minimum(build("retrieval", "hot-0"), 4096)


def test_retrieval_prefixes_dominate_their_tails():
    """The family where caching should matter most."""
    spec = build("retrieval", "hot-0")
    assert spec.prefix_tokens > 10 * (spec.total_tokens - spec.prefix_tokens)


def test_filler_is_deterministic_and_roughly_the_requested_size():
    assert filler(500, "s") == filler(500, "s")
    assert 400 < estimate_tokens(filler(500, "s")) < 650


# --- caller-supplied corpora, no external service --------------------------


def test_a_corpus_can_be_loaded_from_a_file(tmp_path):
    path = tmp_path / "c.jsonl"
    path.write_text("\n".join([
        "# a comment line is skipped",
        json.dumps({"id": "x1", "family": "custom", "segments": [
            {"name": "stable_system", "text": "sys", "tokens": 4096},
            {"name": "turn_tail", "text": "hello"},
        ]}),
    ]))
    specs = load_jsonl(path)
    assert len(specs) == 1
    assert specs[0].prefix_tokens == 4096


def test_supplied_counts_are_trusted_and_marked_measured():
    """A cache minimum is a threshold you clear or do not; an estimate that is
    quietly wrong is worse than one that admits it."""
    measured = Segment("stable_system", "x", 4096, counted=True)
    estimated = Segment("stable_system", "x", 1, counted=False)
    assert PromptSpec("a", "f", [measured]).counts_measured
    assert not PromptSpec("b", "f", [estimated]).counts_measured


def test_generated_corpora_declare_their_counts_are_estimates():
    assert not build("route", "hot-0").counts_measured


def test_the_manifest_identifies_a_corpus_snapshot():
    """A run is only reproducible if the corpus it used is identifiable."""
    a = corpus_manifest([build(f, "hot-0") for f in FAMILIES])
    b = corpus_manifest([build(f, "hot-0") for f in FAMILIES])
    c = corpus_manifest([build(f, "hot-9") for f in FAMILIES])
    assert a["snapshot_id"] == b["snapshot_id"]
    assert a["snapshot_id"] != c["snapshot_id"]
    assert a["all_counts_measured"] is False


def test_cacheable_segments_are_the_shared_ones_only():
    assert "turn_tail" not in CACHEABLE
    assert "session_context" not in CACHEABLE
