import pytest
from sqlalchemy import select
from app.db import SessionLocal
from app.models import CapacityHistory
from .helpers import World, call, reg


# ---------- auth, access, team ----------
def test_register_login_refresh_and_password_rules():
    r = call(None, "POST", "/auth/register", json={"name": "X", "email": "x@u.edu", "password": "short1", "kind": "student"})
    assert r.status_code == 422
    r = call(None, "POST", "/auth/register", json={"name": "X", "email": "x@u.edu", "password": "nodigitshere", "kind": "student"})
    assert r.status_code == 422
    a = reg("Sara", "student")
    dup = call(None, "POST", "/auth/register", json={"name": "S", "email": a["email"].upper(), "password": "Passw0rd!", "kind": "student"})
    assert dup.status_code == 409
    assert call(None, "POST", "/auth/login", json={"email": a["email"], "password": "wrong-pass1"}).status_code == 401
    lg = call(None, "POST", "/auth/login", json={"email": a["email"], "password": "Passw0rd!"}).json()
    assert call({"token": lg["access_token"]}, "GET", "/me").json()["name"] == "Sara"
    assert call({"token": lg["refresh_token"]}, "GET", "/me").status_code == 401  # refresh token is not an access token
    assert call(None, "POST", "/auth/refresh", json={"refresh_token": lg["refresh_token"]}).status_code == 200
    assert call(None, "GET", "/me").status_code == 401


def test_roles_and_project_visibility():
    w = World()
    assert call(w.u["Sara"], "POST", "/projects", json={"title": "t", "start_date": "2026-09-01", "deadline": "2026-10-01"}).status_code == 403
    outsider = reg("Outsider", "student")
    other_sup = reg("Other Sup", "supervisor")
    for who in (outsider, other_sup):
        assert call(who, "GET", f"/projects/{w.pid}").status_code == 404
        assert call(who, "GET", f"/projects/{w.pid}/fairness").status_code == 404
    assert call(w.u["Sara"], "GET", f"/projects/{w.pid}").json()["my_role"] == "member"
    assert call(w.sup, "GET", f"/projects/{w.pid}/fairness").status_code == 200


def test_team_rules():
    w = World(n=6)
    seventh = reg("Seventh", "student")
    r = call(w.sup, "POST", f"/projects/{w.pid}/team/members", json={"email": seventh["email"], "role": "member", "capacity": 5})
    assert r.status_code == 409  # at most 6 including the leader
    w2 = World(n=3)
    nada = reg("Nada", "student")
    assert call(w2.sup, "POST", f"/projects/{w2.pid}/team/members", json={"email": nada["email"], "role": "leader", "capacity": 5}).status_code == 409
    # a student leads at most one team
    p2 = call(w2.sup, "POST", "/projects", json={"title": "Second", "start_date": "2026-09-01", "deadline": "2026-12-01"}).json()["id"]
    assert call(w2.sup, "POST", f"/projects/{p2}/team/members", json={"email": w2.u["Ahmed"]["email"], "role": "leader", "capacity": 5}).status_code == 409
    assert call(w2.sup, "POST", f"/projects/{p2}/team/members", json={"email": w2.u["Ahmed"]["email"], "role": "member", "capacity": 5}).status_code == 201


def test_capacity_changes_are_kept_with_their_date():
    w = World()
    assert call(w.u["Omar"], "PATCH", f"/memberships/{w.m['Omar']}/capacity", json={"capacity": 4}).status_code == 200
    assert call(w.u["Sara"], "PATCH", f"/memberships/{w.m['Omar']}/capacity", json={"capacity": 1}).status_code == 403
    with SessionLocal() as db:
        rows = db.scalars(select(CapacityHistory).where(CapacityHistory.membership_id == w.m["Omar"])).all()
    assert [float(r.capacity) for r in rows] == [10.0, 4.0] and all(r.changed_at for r in rows)


def test_closed_project_is_read_only():
    w = World()
    w.example()
    assert call(w.u["Sara"], "POST", f"/projects/{w.pid}/close").status_code == 403
    assert call(w.sup, "POST", f"/projects/{w.pid}/close").json()["status"] == "closed"
    assert w.task("late", 1, "Sara").status_code == 409
    assert call(w.u["Sara"], "GET", f"/projects/{w.pid}/tasks").status_code == 200


# ---------- tasks ----------
def test_task_rules_reviewer_weight_and_team_size():
    w = World(n=3)
    assert w.task("lead task", 10, "Ahmed").status_code == 422             # leader's own task needs another reviewer
    assert w.task("self", 10, "Sara", reviewer="Sara").status_code == 422   # nobody reviews their own work
    ok = w.task("t1", 60, "Sara")
    assert ok.status_code == 201 and ok.json()["reviewer_id"] == w.m["Ahmed"]  # leader is the default reviewer
    assert w.task("t2", 41, "Mona").status_code == 409                      # weights cannot pass 100
    assert w.task("t3", 40, "Mona").status_code == 201
    assert w.task("by member", 1, "Mona", who="Sara").status_code == 403    # only the leader plans
    tiny = World(n=2)
    assert tiny.task("x", 10, "Sara").status_code == 409                    # team needs at least 3 people


def test_more_than_half_must_confirm_before_planned():
    w = World()
    tid = w.task("t", 20, "Sara").json()["id"]
    assert call(w.u["Sara"], "POST", f"/tasks/{tid}/confirm").json()["status"] == "proposed"
    assert call(w.u["Sara"], "POST", f"/tasks/{tid}/confirm").json()["confirmed_by"] == [w.m["Sara"]]  # no double counting
    assert call(w.u["Mona"], "POST", f"/tasks/{tid}/confirm").json()["status"] == "proposed"           # 2 of 4 is not more than half
    assert call(w.u["Omar"], "POST", f"/tasks/{tid}/confirm").json()["status"] == "planned"            # 3 of 4


# ---------- fairness engine through the API (TC4, TC5, TC6, TC7, TC10) ----------
def test_tc7_alert_fires_on_assigned_work_nothing_finished():
    w = World()
    w.example()
    f = w.fair()
    assert w.levels() == {"Ahmed": "critical", "Sara": "ok", "Mona": "warning", "Omar": "warning"}
    assert {a["level"] for a in f["open_alerts"]} == {"critical", "warning"} and len(f["open_alerts"]) == 3
    assert f["suggestion"]["from_member"] == w.m["Ahmed"] and f["suggestion"]["to_member"] == w.m["Omar"]
    assert f["suggestion"]["task_title"] == "a1"
    msgs = [n["message"] for n in call(w.u["Ahmed"], "GET", "/notifications").json()]
    assert any("Critical alert" in m for m in msgs) and any("Rebalance" in m for m in msgs)
    tasks = call(w.u["Ahmed"], "GET", f"/projects/{w.pid}/tasks").json()
    assert not any(t["status"] == "done" for t in tasks)  # score side: nothing is completed work yet


def test_tc6_alerts_held_until_minimum_task_count():
    w = World(min_tasks=6)
    for t, wt, a in [("t1", 40, "Ahmed"), ("t2", 35, "Sara"), ("t3", 25, "Mona")]:
        w.planned(t, wt, a, "Sara" if a == "Ahmed" else None)
    f = w.fair()
    assert f["held"] and f["reason"] == "not enough data yet" and f["open_alerts"] == [] and f["suggestion"] is None
    assert {s["level"] for s in f["shares"]} == {"held"}


def test_tc4_accept_suggestion_reassigns_logs_and_recalculates():
    w = World()
    ids = w.example()
    sid = w.fair()["suggestion"]["id"]
    assert call(w.u["Sara"], "POST", f"/rebalance/{sid}/accept").status_code == 403   # only the leader
    assert call(w.u["Ahmed"], "POST", f"/rebalance/{sid}/accept").status_code == 200
    assert w.pct() == {"Ahmed": 33, "Sara": 30, "Mona": 15, "Omar": 22}
    assert w.levels() == {"Ahmed": "ok", "Sara": "ok", "Mona": "warning", "Omar": "ok"}
    log = call(w.u["Ahmed"], "GET", f"/tasks/{ids['a1']}/changes").json()
    assert log[-1]["field"] == "assignee_id" and log[-1]["new_value"] == str(w.m["Omar"])
    assert call(w.u["Ahmed"], "POST", f"/rebalance/{sid}/accept").status_code == 409  # already used
    f = w.fair()
    assert f["suggestion"] is None
    assert sorted(a["level"] for a in f["open_alerts"]) == ["warning"]  # Ahmed and Omar resolved; Mona still warns


def test_rejected_suggestion_is_not_nagged_again():
    w = World()
    w.example()
    sid = w.fair()["suggestion"]["id"]
    assert call(w.u["Ahmed"], "POST", f"/rebalance/{sid}/reject").status_code == 200
    assert w.fair()["suggestion"] is None


def test_tc5_part_time_capacity_changes_fair_share():
    w = World(min_tasks=4)
    for t, wt, a in [("t1", 30, "Ahmed"), ("t2", 29, "Sara"), ("t3", 27, "Mona"), ("t4", 14, "Omar")]:
        w.planned(t, wt, a, "Sara" if a == "Ahmed" else None)
    assert w.levels()["Omar"] == "warning"  # equal capacity: 14 vs 25 is -11
    assert call(w.u["Omar"], "PATCH", f"/memberships/{w.m['Omar']}/capacity", json={"capacity": 5}).status_code == 200
    assert set(w.levels().values()) == {"ok"}
    assert w.fair()["open_alerts"] == []  # the warning resolved by itself
    shares = {s["name"]: s["fair_share"] for s in w.fair()["shares"]}
    assert shares["Omar"] == 14.29 and shares["Ahmed"] == 28.57


def test_tc10_split_tasks_only_count_once_the_team_confirms():
    w = World(min_tasks=3)
    for t, wt, a in [("s", 20, "Sara"), ("m", 15, "Mona"), ("o", 10, "Omar")]:
        w.planned(t, wt, a)
    before = w.pct()
    tiny = [w.task(f"tiny{i}", 1, "Mona").json()["id"] for i in range(5)]
    assert w.pct() == before                                       # proposed work is not counted
    for tid in tiny:
        w.plan(tid)
    assert w.pct() != before                                       # counted only after confirmation
    assert w.task("overflow", 60, "Mona").status_code == 409       # and the 100-point cap still holds


# ---------- evidence and review (TC8) ----------
def test_tc8_no_evidence_no_submit_and_rejection_earns_nothing():
    w = World()
    ids = w.example()
    tid = ids["s1"]
    assert w.start_and_log(tid, "Sara", evidence=False).status_code == 201
    r = call(w.u["Sara"], "POST", f"/tasks/{tid}/submit")
    assert r.status_code == 422 and "evidence" in r.json()["detail"]
    assert call(w.u["Sara"], "POST", f"/tasks/{tid}/work-logs", json={"date": "2026-10-02", "description": "d", "hours": 1,
                                                                     "evidence_type": "link", "evidence_ref": "https://x.org/doc"}).status_code == 201
    assert call(w.u["Sara"], "POST", f"/tasks/{tid}/submit").json()["status"] == "in_review"
    assert call(w.u["Sara"], "POST", f"/tasks/{tid}/review", json={"decision": "approved"}).status_code == 403  # not your own work
    assert call(w.u["Ahmed"], "POST", f"/tasks/{tid}/review", json={"decision": "rejected"}).status_code == 422  # needs a reason
    rej = call(w.u["Ahmed"], "POST", f"/tasks/{tid}/review", json={"decision": "rejected", "comment": "add the diagram"})
    assert rej.json()["status"] == "in_progress"
    assert call(w.u["Sara"], "POST", f"/tasks/{tid}/submit").json()["status"] == "in_review"
    assert call(w.u["Ahmed"], "POST", f"/tasks/{tid}/review", json={"decision": "approved"}).json()["status"] == "done"
    notes = [n["message"] for n in call(w.u["Sara"], "GET", "/notifications").json()]
    assert any("rejected (add the diagram)" in m for m in notes) and any("approved" in m for m in notes)
    assert any("submitted for review" in n["message"] for n in call(w.u["Ahmed"], "GET", "/notifications").json())


def test_evidence_files_type_size_and_privacy():
    w = World()
    tid = w.example()["s1"]
    log = w.start_and_log(tid, "Sara", evidence=False).json()
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 100
    up = lambda name, data, mime: call(w.u["Sara"], "POST", f"/work-logs/{log['id']}/evidence", files={"file": (name, data, mime)})
    assert up("../../evil.exe", b"MZ....", "application/x-msdownload").status_code == 415   # type not allowed
    assert up("fake.png", b"not really a png", "image/png").status_code == 415              # content must match the type
    assert up("big.txt", b"a" * (10 * 1024 * 1024 + 1), "text/plain").status_code == 413
    ok = up("../../shot.png", png, "image/png")
    assert ok.status_code == 201 and len(ok.json()["file_ids"]) == 1 and ok.json()["evidence_type"] == "file"
    assert call(w.u["Mona"], "POST", f"/work-logs/{log['id']}/evidence", files={"file": ("a.png", png, "image/png")}).status_code == 403
    fid = ok.json()["file_ids"][0]
    got = call(w.u["Mona"], "GET", f"/evidence/{fid}")
    assert got.status_code == 200 and got.content == png and got.headers["x-content-type-options"] == "nosniff"
    assert "shot.png" in got.headers["content-disposition"] and ".." not in got.headers["content-disposition"]
    assert call(reg("Outsider", "student"), "GET", f"/evidence/{fid}").status_code == 404
    assert call(w.u["Sara"], "POST", f"/tasks/{tid}/submit").json()["status"] == "in_review"  # a file alone is enough


# ---------- weight lock (TC9) ----------
def test_tc9_weight_change_after_start_needs_team_confirmation_and_is_logged():
    w = World()
    ids = w.example()
    tid = ids["s1"]                                       # Sara's 30-point task
    assert w.start_and_log(tid, "Sara").status_code == 201
    v = call(w.u["Ahmed"], "GET", f"/tasks/{tid}").json()["version"]
    blocked = call(w.u["Ahmed"], "PATCH", f"/tasks/{tid}", json={"version": v, "weight": 40, "reason": "bigger than thought"})
    assert blocked.status_code == 409 and "team confirms" in blocked.json()["detail"]
    assert call(w.u["Ahmed"], "GET", f"/tasks/{tid}").json()["weight"] == 30
    cr = call(w.u["Ahmed"], "POST", f"/tasks/{tid}/change-requests", json={"field": "weight", "new_value": "28", "reason": "scope shrank"})
    assert cr.status_code == 201
    cid = cr.json()["id"]
    assert call(w.u["Sara"], "POST", f"/tasks/{tid}/change-requests", json={"field": "weight", "new_value": "5", "reason": "x"}).status_code == 403
    assert call(w.u["Sara"], "POST", f"/change-requests/{cid}/confirm").json()["status"] == "pending"
    assert call(w.u["Mona"], "POST", f"/change-requests/{cid}/confirm").json()["status"] == "pending"   # 2 of 4
    assert call(w.u["Omar"], "POST", f"/change-requests/{cid}/confirm").json()["status"] == "applied"   # 3 of 4
    assert call(w.u["Ahmed"], "GET", f"/tasks/{tid}").json()["weight"] == 28
    log = call(w.u["Ahmed"], "GET", f"/tasks/{tid}/changes").json()
    assert log[-1]["old_value"] in ("30", "30.00") and log[-1]["new_value"] == "28" and "team confirmed" in log[-1]["reason"]
    assert w.fair()  # engine ran
    # before work starts the leader can edit directly; it is logged and the team must confirm again
    t2 = ids["m1"]
    v2 = call(w.u["Ahmed"], "GET", f"/tasks/{t2}").json()["version"]
    ed = call(w.u["Ahmed"], "PATCH", f"/tasks/{t2}", json={"version": v2, "weight": 16, "reason": "re-estimated"})
    assert ed.json()["status"] == "proposed" and ed.json()["confirmed_by"] == []
    assert call(w.u["Ahmed"], "GET", f"/tasks/{t2}/changes").json()[0]["reason"] == "re-estimated"
