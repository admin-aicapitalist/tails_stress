"""Tail-latency stress testing for OpenAI-compatible LLM endpoints.

GuideLLM generates the load; this package makes the results reproducible and
comparable. The split matters: GuideLLM's own report is per-invocation and tied
to its internal schema, so a version bump can silently change what a published
chart means. Everything here funnels into one normalized `summary.json`, and
exactly one module (`reader`) is allowed to know GuideLLM's field names.
"""

__version__ = "0.1.0"
