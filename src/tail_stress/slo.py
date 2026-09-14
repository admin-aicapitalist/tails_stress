"""SLO attainment and goodput, computed here rather than read from GuideLLM.

GuideLLM 0.7.3 does not compute these. The upstream `service_level_objectives`
guide describes a main-branch feature that is not in the released package —
verified by grepping the installed source for `slo`, `attainment` and
`goodput`, which turns up nothing outside the mock server's own latency knobs.

So tail_stress derives them from the per-request records the report retains,
and states the definition rather than inheriting an unstated one:

  A request *conforms* when it succeeded and met every objective that is set
  (ttft_ms, tpot_ms, e2el_ms).

  attainment = conforming / (successful + errored)
  goodput    = conforming / wall-clock duration of the level

Errored requests are counted in the denominator: on a throttled endpoint that
is the whole point, since a 429 is a failure to serve and hiding it would turn
an availability problem into a flattering latency chart.

Incomplete requests are *excluded*. Those were still in flight when our own
max_duration constraint stopped the level — they were cut off by the harness,
not by the server, and charging them to the endpoint would make attainment a
function of how long we chose to run.
"""

from dataclasses import dataclass
from typing import Any

OBJECTIVES = (("ttft_ms", "ttft_ms"), ("tpot_ms", "tpot_ms"), ("e2el_ms", "e2e_ms"))


@dataclass(frozen=True)
class SloResult:
    attainment: float | None
    goodput_rps: float | None
    conforming: int
    considered: int
    excluded_incomplete: int
    per_objective: dict[str, float | None]
    definition: str


def _objectives(slo: dict[str, Any] | None) -> list[tuple[str, str, float]]:
    if not slo:
        return []
    out = []
    for slo_key, record_key in OBJECTIVES:
        threshold = slo.get(slo_key)
        if isinstance(threshold, (int, float)) and threshold > 0:
            out.append((slo_key, record_key, float(threshold)))
    return out


def evaluate(
    records: dict[str, list[dict[str, float | None]]],
    slo: dict[str, Any] | None,
    duration_s: float | None,
) -> SloResult:
    objectives = _objectives(slo)
    successful = records.get("successful") or []
    errored = records.get("errored") or []
    incomplete = records.get("incomplete") or []
    considered = len(successful) + len(errored)

    if not objectives or considered == 0:
        return SloResult(
            attainment=None,
            goodput_rps=None,
            conforming=0,
            considered=considered,
            excluded_incomplete=len(incomplete),
            per_objective={},
            definition="no objectives configured" if not objectives else "no request records",
        )

    conforming = 0
    per_objective_pass = {key: 0 for key, _, _ in objectives}
    for record in successful:
        ok = True
        for slo_key, record_key, threshold in objectives:
            value = record.get(record_key)
            # A missing measurement cannot be shown to meet the objective, so
            # it counts as a miss rather than being quietly skipped.
            if value is not None and value <= threshold:
                per_objective_pass[slo_key] += 1
            else:
                ok = False
        conforming += int(ok)

    attainment = conforming / considered
    goodput = (conforming / duration_s) if duration_s else None

    names = ", ".join(f"{k} <= {t:g}ms" for k, _, t in objectives)
    return SloResult(
        attainment=attainment,
        goodput_rps=goodput,
        conforming=conforming,
        considered=considered,
        excluded_incomplete=len(incomplete),
        per_objective={k: v / considered for k, v in per_objective_pass.items()},
        definition=(
            f"conforming = succeeded and met all of ({names}); "
            f"attainment = conforming / {considered} requests "
            f"(successful + errored; {len(incomplete)} incomplete excluded as "
            "truncated by the duration constraint)"
        ),
    )
