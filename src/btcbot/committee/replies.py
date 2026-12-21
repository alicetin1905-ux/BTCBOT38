"""Parsing and checking what an agent answered.

An answer is used only if it has the exact shape asked for and rests on evidence
that code found back in the snapshot. Nothing is repaired or filled in.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field

from btcbot.contracts.committee import AgentRole
from btcbot.contracts.common import SignalAction

Text = Annotated[str, Field(min_length=1, max_length=1_000)]
Points = Annotated[int, Field(ge=0, le=100)]
Leaf = str | int | float | bool | None


class _Reply(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Evidence(_Reply):
    ref: Text
    value: Annotated[str, Field(max_length=2_000)]
    claim: Text


class AssessmentReply(_Reply):
    direction: Annotated[SignalAction, Field(strict=False)]
    score: Points
    confidence: Points
    evidence: Annotated[list[Evidence], Field(max_length=12)]
    contradictions: Annotated[list[Text], Field(max_length=12)]
    missing_data: Annotated[list[Text], Field(max_length=12)]
    invalidation: Text | None
    recommendation: Text


class RiskReply(AssessmentReply):
    veto: bool
    veto_reason: Text | None


class HeadReply(AssessmentReply):
    strategy_id: Text | None
    unresolved: Annotated[list[Text], Field(max_length=20)]


class Challenge(_Reply):
    to_role: Annotated[AgentRole, Field(strict=False)]
    argument: Text
    evidence: Annotated[list[Evidence], Field(max_length=10)]


class ChallengeReply(_Reply):
    challenges: Annotated[list[Challenge], Field(max_length=10)]


def leaves(payload: str) -> dict[str, Leaf]:
    """Every single value in the snapshot by its dotted path."""
    out: dict[str, Leaf] = {}

    def walk(prefix: str, v: Any) -> None:
        if isinstance(v, Mapping):
            for k, x in v.items():
                walk(f"{prefix}.{k}" if prefix else str(k), x)
        else:
            out[prefix] = v

    walk("", json.loads(payload))
    return out


def same_value(actual: Leaf, quoted: str) -> bool:
    """Whether ``quoted`` is ``actual``, possibly rounded (at most 2% off)."""
    q = quoted.strip().strip('"').strip()
    if actual is None or isinstance(actual, bool | str):
        want = "null" if actual is None else str(actual)
        return q.casefold() == want.casefold()
    try:
        d = Decimal(q.removesuffix("%").replace(",", ""))
    except InvalidOperation:
        return False
    if not d.is_finite():
        return False
    value, real = float(d), float(actual)
    exponent = d.as_tuple().exponent
    assert isinstance(exponent, int)  # finite
    half_unit = 0.5 * 10.0 ** min(exponent, 0)
    return value == real or (
        abs(value - real) <= half_unit * (1 + 1e-9) and math.isclose(value, real, rel_tol=0.02)
    )


def check_evidence(
    items: Sequence[Evidence], known: Mapping[str, Leaf]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(verified, rejected). Verified items carry the snapshot's own value."""
    good: list[str] = []
    bad: list[str] = []
    seen: set[str] = set()
    for e in items:
        if e.ref not in known:
            bad.append(f"{e.ref}={e.value}: no such value in the snapshot ({e.claim})")
        elif not same_value(known[e.ref], e.value):
            bad.append(f"{e.ref}={e.value}: the snapshot says {known[e.ref]} ({e.claim})")
        elif e.ref not in seen:  # one value cited twice is one piece of evidence
            seen.add(e.ref)
            good.append(f"{e.ref}={known[e.ref]}: {e.claim}")
    return tuple(good), tuple(bad)
