import itertools
import threading
from fastapi.testclient import TestClient
from app.main import app

_n = itertools.count(1)
NAMES = ["Ahmed", "Sara", "Mona", "Omar", "Nada", "Hoda"]


def call(who, method, url, **kw):
    """Every call uses its own client, so threads never share one."""
    h = {"Authorization": f"Bearer {who['token']}"} if who else {}
    return TestClient(app).request(method, "/api/v1" + url, headers=h, **kw)


def reg(name, kind):
    email = f"{name.lower().replace(' ', '.')}{next(_n)}@uni.edu"
    r = call(None, "POST", "/auth/register", json={"name": name, "email": email, "password": "Passw0rd!", "kind": kind})
    assert r.status_code == 201, r.text
    return {"token": r.json()["access_token"], "id": r.json()["user_id"], "email": email, "name": name}


class World:
    """A supervisor, a project and a team. Ahmed leads; capacities are equal unless given."""

    def __init__(self, n=4, min_tasks=5, capacity=10):
        self.sup = reg("Dr Supervisor", "supervisor")
        self.u = {nm: reg(nm, "student") for nm in NAMES[:n]}
        r = call(self.sup, "POST", "/projects", json={"title": "Capstone", "start_date": "2026-09-01",
                                                      "deadline": "2027-01-15", "min_task_count": min_tasks})
        assert r.status_code == 201, r.text
        self.pid = r.json()["id"]
        self.m = {}
        for i, nm in enumerate(self.u):
            r = call(self.sup, "POST", f"/projects/{self.pid}/team/members",
                     json={"email": self.u[nm]["email"], "role": "leader" if i == 0 else "member", "capacity": capacity})
            assert r.status_code == 201, r.text
            self.m[nm] = r.json()["id"]

    def task(self, title, weight, assignee, reviewer=None, who="Ahmed"):
        body = {"title": title, "weight": weight, "assignee_id": self.m[assignee]}
        if reviewer:
            body["reviewer_id"] = self.m[reviewer]
        return call(self.u[who], "POST", f"/projects/{self.pid}/tasks", json=body)

    def plan(self, tid):
        for nm in list(self.u)[1:]:
            r = call(self.u[nm], "POST", f"/tasks/{tid}/confirm")
            assert r.status_code == 200, r.text
            if r.json()["status"] == "planned":
                return r.json()
        raise AssertionError("task never became planned")

    def planned(self, title, weight, assignee, reviewer=None):
        r = self.task(title, weight, assignee, reviewer)
        assert r.status_code == 201, r.text
        return self.plan(r.json()["id"])

    def example(self):
        """The worked example: Ahmed 45 (12 + 33), Sara 30, Mona 15, Omar 10."""
        ids = {}
        for t, w, a, rv in [("a1", 12, "Ahmed", "Sara"), ("a2", 33, "Ahmed", "Sara"), ("s1", 30, "Sara", None),
                            ("m1", 15, "Mona", None), ("o1", 10, "Omar", None)]:
            ids[t] = self.planned(t, w, a, rv)["id"]
        return ids

    def fair(self, who="Ahmed"):
        r = call(self.u[who], "GET", f"/projects/{self.pid}/fairness")
        assert r.status_code == 200, r.text
        return r.json()

    def levels(self, who="Ahmed"):
        return {s["name"]: s["level"] for s in self.fair(who)["shares"]}

    def pct(self, who="Ahmed"):
        return {s["name"]: round(s["actual_share"]) for s in self.fair(who)["shares"]}

    def start_and_log(self, tid, who, evidence=True):
        assert call(self.u[who], "POST", f"/tasks/{tid}/start").status_code == 200
        body = {"date": "2026-10-01", "description": "worked", "hours": 2}
        if evidence:
            body.update(evidence_type="note", evidence_ref="notes in the team drive")
        return call(self.u[who], "POST", f"/tasks/{tid}/work-logs", json=body)


def race(*fns):
    """Run callables at the same instant on separate threads; return their results in order."""
    gate, out = threading.Barrier(len(fns)), [None] * len(fns)

    def run(i, f):
        gate.wait()
        out[i] = f()

    ts = [threading.Thread(target=run, args=(i, f)) for i, f in enumerate(fns)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    return out
