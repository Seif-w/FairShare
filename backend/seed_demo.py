"""Loads the worked example from the case study into a running FairShare server.
Usage (server must be running):  python seed_demo.py            add demo data
                                  python seed_demo.py --reset    wipe ALL data first, then add it
Optional: set FAIRSHARE_API=http://localhost:8000/api/v1 if the server is elsewhere."""
import os
import sys
import httpx

API = os.environ.get("FAIRSHARE_API", "http://localhost:8000/api/v1")
PASSWORD = "Demo1234"
c = httpx.Client(base_url=API, timeout=30)

if "--reset" in sys.argv:
    from app.db import engine
    from app.models import Base
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    print("All data wiped.")


def signup(name, email, kind):
    r = c.post("/auth/register", json={"name": name, "email": email, "password": PASSWORD, "kind": kind})
    if r.status_code == 409:
        r = c.post("/auth/login", json={"email": email, "password": PASSWORD})
    r.raise_for_status()
    return {"Authorization": "Bearer " + r.json()["access_token"]}


def ok(r):
    if r.status_code >= 400:
        sys.exit(f"Stopped: {r.status_code} {r.text}\nIf demo data already exists, run:  python seed_demo.py --reset")
    return r.json()


sup = signup("Dr Supervisor", "supervisor@demo.edu", "supervisor")
names = ["Ahmed", "Sara", "Mona", "Omar"]
stu = {n: signup(n, f"{n.lower()}@demo.edu", "student") for n in names}
pid = ok(c.post("/projects", headers=sup, json={"title": "Capstone demo", "start_date": "2026-09-01",
                                                 "deadline": "2027-01-15", "min_task_count": 5}))["id"]
mid = {}
for i, n in enumerate(names):
    mid[n] = ok(c.post(f"/projects/{pid}/team/members", headers=sup,
                       json={"email": f"{n.lower()}@demo.edu", "role": "leader" if i == 0 else "member",
                             "capacity": 10}))["id"]
for title, w, who, rev in [("Research", 12, "Ahmed", "Sara"), ("Backend", 33, "Ahmed", "Sara"),
                           ("Interface", 30, "Sara", None), ("Testing", 15, "Mona", None), ("Report", 10, "Omar", None)]:
    body = {"title": title, "weight": w, "assignee_id": mid[who]}
    if rev:
        body["reviewer_id"] = mid[rev]
    t = ok(c.post(f"/projects/{pid}/tasks", headers=stu["Ahmed"], json=body))
    for n in names[1:]:  # more than half of the team confirms
        t = ok(c.post(f"/tasks/{t['id']}/confirm", headers=stu[n]))

f = ok(c.get(f"/projects/{pid}/fairness", headers=stu["Ahmed"]))
print(f"\nProject {pid} is ready.  Fairness now:")
for s in f["shares"]:
    print(f"  {s['name']:6} fair {s['fair_share']:5.1f}%  actual {s['actual_share']:5.1f}%  gap {s['gap']:+6.1f}  {s['level']}")
if f["suggestion"]:
    sg = f["suggestion"]
    print(f"\nSuggestion #{sg['id']}: move '{sg['task_title']}' to {next(s['name'] for s in f['shares'] if s['member_id'] == sg['to_member'])}")
print(f"\nLog in at /docs with any of these (password {PASSWORD}):")
for e in ["supervisor", "ahmed", "sara", "mona", "omar"]:
    print(f"  {e}@demo.edu")
