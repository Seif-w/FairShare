"""Fairness Engine: a pure module. No database, no I/O, no clock.

Same input always gives the same output, so web and Android (which only
display what the API returns) always see identical results.
All maths uses exact fractions, so a gap of exactly 10.0 is a warning
and never 9.999999.
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Optional, Sequence

WARNING_AT = Fraction(10)   # percentage points
CRITICAL_AT = Fraction(20)
SUGGESTABLE_STATUS = "planned"  # weight is locked once work starts


def _frac(x) -> Fraction:
    return x if isinstance(x, Fraction) else Fraction(str(x))


@dataclass(frozen=True)
class Member:
    id: str
    capacity: object  # hours per week


@dataclass(frozen=True)
class Task:
    id: str
    weight: object
    assignee_id: str
    status: str = "planned"


@dataclass(frozen=True)
class MemberShare:
    member_id: str
    fair_share: Fraction    # percent
    actual_share: Fraction  # percent
    gap: Fraction           # percentage points
    level: str              # ok | warning | critical | held

    def to_dict(self) -> dict:
        r = lambda f: round(float(f), 2)
        return {"member_id": self.member_id, "fair_share": r(self.fair_share),
                "actual_share": r(self.actual_share), "gap": r(self.gap),
                "level": self.level}


@dataclass(frozen=True)
class Suggestion:
    task_id: str
    from_member: str
    to_member: str


@dataclass(frozen=True)
class Result:
    held: bool
    reason: Optional[str]
    shares: list
    suggestion: Optional[Suggestion]

    def by_member(self) -> dict:
        return {s.member_id: s for s in self.shares}

    def to_dict(self) -> dict:
        s = self.suggestion
        return {"held": self.held, "reason": self.reason,
                "shares": [x.to_dict() for x in self.shares],
                "suggestion": None if not s else
                {"task_id": s.task_id, "from_member": s.from_member, "to_member": s.to_member}}


def level_for(gap: Fraction) -> str:
    g = abs(gap)
    return "critical" if g >= CRITICAL_AT else "warning" if g >= WARNING_AT else "ok"


def compute(members: Sequence[Member], tasks: Sequence[Task], min_task_count: int) -> Result:
    if not members:
        raise ValueError("team has no members")
    caps = {m.id: _frac(m.capacity) for m in members}
    if any(c < 0 for c in caps.values()) or sum(caps.values()) == 0:
        raise ValueError("total capacity must be positive")
    for t in tasks:
        if t.assignee_id not in caps:
            raise ValueError(f"task {t.id} assigned to non-member {t.assignee_id}")

    total_cap = sum(caps.values())
    total_w = sum((_frac(t.weight) for t in tasks), Fraction(0))
    held, reason = False, None
    if len(tasks) < min_task_count:
        held, reason = True, "not enough data yet"
    elif total_w == 0:
        held, reason = True, "no task weight yet"

    mine = {m.id: Fraction(0) for m in members}
    for t in tasks:
        mine[t.assignee_id] += _frac(t.weight)

    shares = []
    for m in members:
        fair = caps[m.id] / total_cap * 100
        actual = mine[m.id] / total_w * 100 if total_w else Fraction(0)
        gap = actual - fair
        shares.append(MemberShare(m.id, fair, actual, gap, "held" if held else level_for(gap)))

    sug = None if held else _suggest(shares, tasks, total_w)
    return Result(held, reason, shares, sug)


def _suggest(shares, tasks, total_w) -> Optional[Suggestion]:
    """Critical gap -> move ONE task from largest positive gap to largest negative gap.

    Design call (flagged): among the giver's still-Planned tasks, pick the one that
    leaves the two members' worst gap smallest; ties go to the lowest task id.
    """
    if not any(s.level == "critical" for s in shares):
        return None
    giver = max(shares, key=lambda s: (s.gap, s.member_id))
    taker = min(shares, key=lambda s: (s.gap, s.member_id))
    if giver.gap <= 0 or taker.gap >= 0 or giver.member_id == taker.member_id:
        return None
    cands = [t for t in tasks if t.assignee_id == giver.member_id and t.status == SUGGESTABLE_STATUS]
    if not cands:
        return None

    def worst(t):
        pts = _frac(t.weight) / total_w * 100
        return max(abs(giver.gap - pts), abs(taker.gap + pts)), str(t.id)

    best = min(cands, key=worst)
    return Suggestion(best.id, giver.member_id, taker.member_id)


def apply_suggestion(tasks: Sequence[Task], s: Suggestion) -> list:
    """What 'leader accepts' does to the data, before the engine re-runs."""
    return [Task(t.id, t.weight, s.to_member, t.status) if t.id == s.task_id else t for t in tasks]
