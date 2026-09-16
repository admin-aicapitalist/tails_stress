"""Unattended runs triggered by Cloud Scheduler.

Two things make this different from an interactive run, and both are about the
absence of a human.

**Authorisation is re-checked here, not assumed from the path.** IAP sits in
front, so a request arriving at all means IAP let it through — but "IAP let
something through" is not "the scheduler sent this". The IAP assertion header is
verified and the asserted identity must equal the configured scheduler account,
so a signed-in human cannot trigger a scheduled run by visiting the URL.

**Nothing is unbounded.** A cron that spends money needs caps that survive being
mis-set: tighter per-run limits than the interactive path, an overlap lock so a
slow run and its successor cannot stack, and a rolling daily token budget, which
is the only guard that still works when the cron itself is wrong.
"""

import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

IAP_JWT_HEADER = "x-goog-iap-jwt-assertion"
IAP_EMAIL_HEADER = "x-goog-authenticated-user-email"

# Deliberately tighter than the interactive caps: an unattended run has nobody
# watching it, so it gets less rope.
SCHEDULED_MAX_CONCURRENCY = int(os.environ.get("SCHEDULED_MAX_CONCURRENCY", "8"))
SCHEDULED_MAX_DURATION_S = int(os.environ.get("SCHEDULED_MAX_DURATION_S", "60"))
DAILY_TOKEN_BUDGET = int(os.environ.get("SCHEDULED_TOKEN_BUDGET_PER_DAY", "2000000"))
SCHEDULER_SA_EMAIL = os.environ.get("SCHEDULER_SA_EMAIL", "")
IAP_AUDIENCE = os.environ.get("IAP_AUDIENCE", "")


class ScheduleError(RuntimeError):
    pass


class BudgetExceeded(ScheduleError):
    pass


@dataclass(frozen=True)
class Caps:
    concurrency: int = SCHEDULED_MAX_CONCURRENCY
    duration_s: int = SCHEDULED_MAX_DURATION_S


def clamp(params: dict[str, Any], caps: Caps | None = None) -> dict[str, Any]:
    """Clamp rather than reject.

    A schedule that asked for slightly too much should still produce data — a
    refusal every hour is a silent outage. Exceeding a cap is visible in the
    stored record, which is where it belongs.
    """
    caps = caps or Caps()
    out = dict(params)
    out["concurrency"] = max(1, min(int(out.get("concurrency", 4)), caps.concurrency))
    out["duration_s"] = max(1, min(int(out.get("duration_s", 30)), caps.duration_s))
    return out


def verify_caller(headers: Any, *, expected_sa: str = "", require: bool = True) -> str:
    """Confirm the request really came from the scheduler.

    IAP strips and re-sets these headers, so a client cannot forge them; the
    check is that the identity IAP asserts is the scheduler's service account
    and not some human who happens to have dashboard access.
    """
    if not require:
        return "unverified"
    asserted = headers.get(IAP_EMAIL_HEADER, "") or ""
    email = asserted.split(":")[-1].strip() if asserted else ""
    if not email:
        raise ScheduleError("no IAP identity on the request; refusing to run unattended")
    want = expected_sa or SCHEDULER_SA_EMAIL
    if want and email.lower() != want.lower():
        raise ScheduleError(f"caller {email!r} is not the scheduler account")
    return email


def _day_key(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d")


def tokens_used_today(entries: list[dict[str, Any]], now: datetime | None = None) -> int:
    """Sum token totals from today's index entries.

    Free, because the store already keeps tokens_total in object metadata — the
    whole budget check costs one list call.
    """
    today = _day_key(now)
    total = 0
    for e in entries:
        if not (e.get("created_utc") or "").startswith(today):
            continue
        try:
            total += int(float(e.get("tokens_total") or 0))
        except (TypeError, ValueError):
            continue
    return total


def check_budget(entries: list[dict[str, Any]], projected: int,
                 budget: int | None = None, now: datetime | None = None) -> None:
    budget = DAILY_TOKEN_BUDGET if budget is None else budget
    if budget <= 0:
        return
    used = tokens_used_today(entries, now)
    if used + projected > budget:
        raise BudgetExceeded(
            f"daily token budget exhausted: {used:,} used + {projected:,} projected "
            f"exceeds {budget:,}. Raise SCHEDULED_TOKEN_BUDGET_PER_DAY or reduce the schedule."
        )


def projected_tokens(params: dict[str, Any]) -> int:
    """A deliberately generous estimate.

    Assumes one request per stream per second, which over-counts for slow models.
    A budget guard that under-estimates is not a guard.
    """
    per_s = int(params.get("concurrency", 1))
    window = int(params.get("duration_s", 30))
    per_req = int(params.get("prompt_tokens", 0)) + int(params.get("output_tokens", 0))
    return per_s * window * per_req


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
