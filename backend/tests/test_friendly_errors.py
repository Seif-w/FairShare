"""A person must never see technical text. Every refusal is one plain sentence."""
import pytest
from .helpers import World, call, reg

TECH = ("{", "[", "value_error", "POST ", "GET ", "/api", "null", "None", "_id", "uuid", "Traceback")


def plain(r, code):
    d = r.json()["detail"]
    assert r.status_code == code and isinstance(d, str) and d[0].isupper() and d.endswith((".", "?"))
    assert not any(t in d for t in TECH), d
    return d


def test_form_mistakes_are_explained_like_a_person_would():
    reg_ = lambda **k: call(None, "POST", "/auth/register", json={"name": "A", "email": "a@u.edu", "password": "Passw0rd!", "kind": "student", **k})
    assert "name@university.edu" in plain(reg_(email="many"), 422)
    assert plain(call(None, "POST", "/auth/register", json={"name": "A", "email": "a@u.edu", "kind": "student"}), 422) == "Please fill in your password."
    assert "at least 8" in plain(reg_(password="short1"), 422)
    plain(reg_(kind="alien"), 422)
    plain(call(None, "POST", "/auth/login", json={"email": "nobody@u.edu", "password": "Passw0rd1"}), 401)
    plain(call(None, "GET", "/me"), 401)


def test_every_rule_refusal_reads_as_plain_language():
    w = World()
    ids = w.example()
    s = w.u["Sara"]
    plain(w.task("x", 0, "Sara"), 422)                                            # weight out of range
    plain(w.task("x", 50, "Sara"), 409)                                           # over 100 points
    plain(w.task("lead", 5, "Ahmed", reviewer="Ahmed"), 422)                      # reviewer = assignee
    plain(call(s, "POST", f"/projects/{w.pid}/tasks", json={"title": "x", "weight": 5, "assignee_id": w.m["Sara"]}), 403)
    plain(call(s, "POST", f"/tasks/{ids['s1']}/submit"), 409)                     # not started
    w.start_and_log(ids["s1"], "Sara", evidence=False)
    plain(call(s, "POST", f"/tasks/{ids['s1']}/submit"), 422)                     # no evidence
    plain(call(w.u["Mona"], "POST", f"/tasks/{ids['s1']}/start"), 403)
    plain(call(s, "POST", f"/tasks/{ids['s1']}/work-logs", json={"date": "2026-10-01", "description": "d", "hours": 30}), 422)
    plain(call(s, "POST", f"/tasks/{ids['s1']}/work-logs", json={"date": "2026-10-01", "description": "d", "hours": 1, "evidence_type": "link", "evidence_ref": "nope"}), 422)
    v = call(w.u["Ahmed"], "GET", f"/tasks/{ids['s1']}").json()["version"]
    assert "team confirms" in plain(call(w.u["Ahmed"], "PATCH", f"/tasks/{ids['s1']}", json={"version": v, "weight": 31, "reason": "r"}), 409)
    plain(call(w.u["Ahmed"], "PATCH", f"/tasks/{ids['s1']}", json={"version": v - 1, "title": "t", "reason": "r"}), 409)
    plain(call(w.u["Ahmed"], "POST", f"/tasks/{ids['s1']}/review", json={"decision": "rejected"}), 422)
    plain(call(reg("Outsider", "student"), "GET", f"/projects/{w.pid}"), 404)
    sid = w.fair()["suggestion"]["id"]
    plain(call(s, "POST", f"/rebalance/{sid}/accept"), 403)
    plain(call(w.sup, "POST", f"/projects/{w.pid}/team/members", json={"email": "ghost@u.edu", "role": "member", "capacity": 5}), 404)
    plain(call(s, "POST", f"/work-logs/999/evidence", files={"file": ("a.png", b"x", "image/png")}), 404)
