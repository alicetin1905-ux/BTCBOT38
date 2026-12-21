"""Score, threshold and disagreements: computed by code, never by a model."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal

from btcbot.config.models import CommitteeWeights
from btcbot.contracts.committee import COMPONENT_ROLES, AgentAssessment, AgentRole
from btcbot.contracts.common import SignalAction


def weights_of(w: CommitteeWeights) -> dict[str, Decimal]:
    return {name: getattr(w, name) for name in COMPONENT_ROLES}


def component_scores(
    action: SignalAction, revised: Mapping[AgentRole, AgentAssessment]
) -> dict[str, float]:
    """How much each agent supports ``action``. An agent that prefers another
    direction, or no trade, gives no support: its score is not averaged away."""
    return {
        name: revised[role].score if revised[role].direction is action else 0.0
        for name, role in COMPONENT_ROLES.items()
    }


def final_score(scores: Mapping[str, float], weights: Mapping[str, Decimal]) -> Decimal:
    return sum((weights[k] * Decimal(str(s)) for k, s in scores.items()), Decimal(0))


def disagreements(
    initial: Sequence[AgentAssessment], revised: Sequence[AgentAssessment]
) -> tuple[str, ...]:
    """Different directions in the last round, and every change of direction."""
    out: list[str] = []
    last = {a.agent_role: a for a in (*initial, *revised)}
    if len({a.direction for a in last.values()}) > 1:
        out.append(
            "directions differ: "
            + ", ".join(
                f"{r.value} {last[r].direction.value} {last[r].score:g}"
                for r in AgentRole
                if r in last
            )
        )
    first = {a.agent_role: a for a in initial}
    for a in revised:
        before = first.get(a.agent_role)
        if before is not None and before.direction is not a.direction:
            out.append(
                f"{a.agent_role.value} changed from {before.direction.value}"
                f" to {a.direction.value} after the debate"
            )
    return tuple(out)
