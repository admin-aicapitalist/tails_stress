"""Interactive load console: set parameters, press Go, watch the tail move.

This is deliberately *not* GuideLLM. GuideLLM is the rigorous batch instrument —
reproducible, provenance-stamped, the thing whose numbers belong in a writeup.
This is the exploratory one: a direct async driver that streams every request's
outcome to a browser as it happens, so you can feel where an endpoint breaks
before committing to a measured run.

Keeping them separate is the point. Anything published should come from
`tail-stress run`; this answers "what should I even measure?".
"""
