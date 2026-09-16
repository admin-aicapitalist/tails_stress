"""Remove caller-supplied secrets from anything on its way to a client.

Defence in depth. Nothing should put a key into an error message, but error
text is assembled by libraries we do not control — an httpx exception can carry
a URL, and a provider's error body can echo a header — so the last step before
text reaches the browser removes any secret the run is holding.

Mirrors `flags.redact_argv` on the batch side.
"""

REDACTED = "***REDACTED***"

# Below this length a "secret" is more likely to be a common substring than a
# credential, and blanket-replacing it would mangle unrelated text.
MIN_SECRET_LEN = 8


def scrub(text: str, secrets: set[str] | None = None) -> str:
    for secret in secrets or ():
        if secret and len(secret) >= MIN_SECRET_LEN:
            text = text.replace(secret, REDACTED)
    return text
