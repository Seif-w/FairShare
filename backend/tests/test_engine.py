from fractions import Fraction as F
import pytest
from app.engine import Member, Task, compute, apply_suggestion

EQ = [Member(n, 10) for n in ("Ahmed", "Sara", "Mona", "Omar")]


def one_each(weights, members=EQ):
    return [Task(f"t{i}", w, m.id) for i, (m, w) in enumerate(zip(members, weights)) if w]


def levels(r):
    return {s.member_id: s.level for s in r.shares}


def pct(r):
    return {s.member_id: int(s.actual_share) for s in r.shares}


def test_tc1_balanced():
    r = compute(EQ, one_each([25, 25, 25, 25]), 4)
    assert set(levels(r).values()) == {"ok"} and r.suggestion is None


def test_tc2_small_gap_warning_boundary_is_exact():
    r = compute(EQ, one_each([35, 25, 20, 20]), 4)
    assert levels(r) == {"Ahmed": "warning", "Sara": "ok", "Mona": "ok", "Omar": "ok"}
    assert r.by_member()["Ahmed"].gap == F(10)


# Worked example from the brief. Ahmed holds a 12 and a 33 (=45).
EXAMPLE = [Task("a1", 12, "Ahmed"), Task("a2", 33, "Ahmed"), Task("s1", 30, "Sara"),
           Task("m1", 15, "Mona"), Task("o1", 10, "Omar")]


def test_tc3_big_gap_critical_and_suggestion():
    r = compute(EQ, EXAMPLE, 5)
    assert levels(r) == {"Ahmed": "critical", "Sara": "ok", "Mona": "warning", "Omar": "warning"}
    assert [r.by_member()[m].gap for m in ("Ahmed", "Sara", "Mona", "Omar")] == [20, 5, -10, -15]
    s = r.suggestion
    assert (s.task_id, s.from_member, s.to_member) == ("a1", "Ahmed", "Omar")


def test_tc4_accept_suggestion():
    r = compute(EQ, EXAMPLE, 5)
    r2 = compute(EQ, apply_suggestion(EXAMPLE, r.suggestion), 5)
    assert pct(r2) == {"Ahmed": 33, "Sara": 30, "Mona": 15, "Omar": 22}
    assert levels(r2) == {"Ahmed": "ok", "Sara": "ok", "Mona": "warning", "Omar": "ok"}


def test_tc5_part_time_capacity_not_flagged():
    caps = [Member("Ahmed", 2), Member("Sara", 2), Member("Mona", 2), Member("Omar", 1)]
    r = compute(caps, one_each([30, 29, 27, 14], caps), 4)
    assert set(levels(r).values()) == {"ok"}
    # an equal split would have wrongly flagged Omar (about -11)
    wrong = compute(EQ, one_each([30, 29, 27, 14]), 4)
    assert wrong.by_member()["Omar"].level == "warning"


def test_tc6_too_few_tasks_alerts_held():
    r = compute(EQ, one_each([40, 35, 25, 0]), 6)
    assert r.held and r.reason == "not enough data yet"
    assert set(levels(r).values()) == {"held"} and r.suggestion is None


def test_tc7_alert_on_assigned_work_nothing_finished():
    tasks = [Task(f"t{i}", w, m, "planned") for i, (m, w) in enumerate(
        [("Ahmed", 25), ("Ahmed", 20), ("Sara", 30), ("Mona", 15), ("Omar", 10)])]
    assert compute(EQ, tasks, 5).by_member()["Ahmed"].level == "critical"


def test_suggestion_never_moves_locked_work():
    t = [Task("a1", 12, "Ahmed", "in_progress"), Task("a2", 33, "Ahmed", "in_review"),
         Task("s1", 30, "Sara"), Task("m1", 15, "Mona"), Task("o1", 10, "Omar")]
    assert compute(EQ, t, 5).suggestion is None


def test_rejects_non_member_assignee_and_zero_capacity():
    with pytest.raises(ValueError):
        compute(EQ, [Task("x", 10, "Ghost")], 1)
    with pytest.raises(ValueError):
        compute([Member("a", 0)], [], 0)


def test_deterministic():
    assert compute(EQ, EXAMPLE, 5) == compute(EQ, list(reversed(EXAMPLE)), 5)
