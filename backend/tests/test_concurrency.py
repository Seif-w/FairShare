"""Two writes at the same instant against the same row. Exactly one may win."""
from sqlalchemy import select, func
from app.db import SessionLocal
from app.models import Alert, ChangeLog, Task
from .helpers import World, call, race


def test_two_task_creations_cannot_both_pass_the_100_point_cap():
    w = World()
    out = race(lambda: w.task("a", 60, "Sara"), lambda: w.task("b", 60, "Mona"))
    assert sorted(r.status_code for r in out) == [201, 409]
    with SessionLocal() as db:
        assert db.scalar(select(func.sum(Task.weight))) == 60


def test_two_edits_of_the_same_task_weight_one_wins():
    w = World()
    tid = w.task("t", 20, "Sara").json()["id"]
    patch = lambda wt: lambda: call(w.u["Ahmed"], "PATCH", f"/tasks/{tid}", json={"version": 1, "weight": wt, "reason": "r"})
    out = race(patch(30), patch(40))
    assert sorted(r.status_code for r in out) == [200, 409]
    final = call(w.u["Ahmed"], "GET", f"/tasks/{tid}").json()
    assert final["version"] == 2 and final["weight"] in (30, 40)
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(ChangeLog).where(ChangeLog.task_id == tid)) == 1


def test_two_assignee_changes_at_once_one_wins():
    w = World()
    tid = w.task("t", 20, "Sara").json()["id"]
    to = lambda nm: lambda: call(w.u["Ahmed"], "PATCH", f"/tasks/{tid}",
                                 json={"version": 1, "assignee_id": w.m[nm], "reason": "r"})
    out = race(to("Mona"), to("Omar"))
    assert sorted(r.status_code for r in out) == [200, 409]


def test_double_click_on_accept_rebalance_applies_once():
    w = World()
    ids = w.example()
    sid = w.fair()["suggestion"]["id"]
    accept = lambda: call(w.u["Ahmed"], "POST", f"/rebalance/{sid}/accept")
    out = race(accept, accept, accept)
    assert sorted(r.status_code for r in out) == [200, 409, 409]
    assert w.pct() == {"Ahmed": 33, "Sara": 30, "Mona": 15, "Omar": 22}
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(ChangeLog).where(ChangeLog.task_id == ids["a1"])) == 1


def test_simultaneous_confirmations_plan_the_task_once_and_never_duplicate_alerts():
    # the 5th task gets its confirmations at the same instant
    w2 = World()
    for t, wt, a, rv in [("a1", 12, "Ahmed", "Sara"), ("a2", 33, "Ahmed", "Sara"), ("s1", 30, "Sara", None), ("m1", 15, "Mona", None)]:
        w2.planned(t, wt, a, rv)
    tid = w2.task("o1", 10, "Omar").json()["id"]
    conf = lambda nm: lambda: call(w2.u[nm], "POST", f"/tasks/{tid}/confirm")
    assert call(w2.u["Sara"], "POST", f"/tasks/{tid}/confirm").json()["status"] == "proposed"
    out = race(conf("Mona"), conf("Omar"), conf("Ahmed"))
    assert all(r.status_code == 200 for r in out)
    final = call(w2.u["Ahmed"], "GET", f"/tasks/{tid}").json()
    assert final["status"] == "planned" and final["version"] == 2  # planned exactly once
    with SessionLocal() as db:
        open_per_member = db.execute(select(Alert.membership_id, func.count()).where(Alert.status == "open")
                                     .group_by(Alert.membership_id)).all()
    assert open_per_member and all(n == 1 for _, n in open_per_member)
