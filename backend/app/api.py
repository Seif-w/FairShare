"""/api/v1: the single REST contract used by both the website and the Android app."""
from __future__ import annotations
import datetime as dt
import re
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Literal, Optional
import jwt
from fastapi import APIRouter, Depends, File, UploadFile
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, EmailStr, Field, model_validator
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session
from sqlalchemy import func
from .config import get_settings
from .db import get_db
from .models import (Alert, CapacityHistory, ChangeLog, ChangeRequest, ChangeRequestConfirmation, EvidenceFile,
                     Membership, Notification, Project, RebalanceSuggestion, Review, Task, TaskConfirmation, Team,
                     User, WorkLog, now)
from .security import hash_password, make_token, read_token, verify_password
from . import services as sv
from .services import http

def _notify(db, uid, msg):
    from app.models import Notification
    try:
        db.add(Notification(user_id=uid, message=msg))
    except Exception:
        pass


router = APIRouter(prefix="/api/v1")
bearer = HTTPBearer(auto_error=False)


# ---------- auth ----------
def current_user(cred: Optional[HTTPAuthorizationCredentials] = Depends(bearer), db: Session = Depends(get_db, scope="function")) -> User:
    try:
        u = db.get(User, read_token(cred.credentials, "access")) if cred else None
    except jwt.PyJWTError:
        u = None
    if not u:
        raise http(401, "Please sign in to continue.")
    return u


class RegisterIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    email: EmailStr
    password: str
    kind: Literal["supervisor", "student"]
    invite_code: Optional[str] = None


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class TokensOut(BaseModel):
    access_token: str
    refresh_token: str
    user_id: int
    kind: str


class UserOut(BaseModel):
    id: int
    name: str
    email: str
    kind: str


def tokens(u: User) -> TokensOut:
    return TokensOut(access_token=make_token(u.id, "access"), refresh_token=make_token(u.id, "refresh"),
                     user_id=u.id, kind=u.kind)


@router.post("/auth/register", response_model=TokensOut, status_code=201, tags=["auth"])
def register(b: RegisterIn, db: Session = Depends(get_db, scope="function")):
    if len(b.password) < 8 or not re.search(r"[A-Za-z]", b.password) or not re.search(r"\d", b.password):
        raise http(422, "Your password needs at least 8 characters, including a letter and a number.")
    code = get_settings().supervisor_invite_code
    if b.kind == "supervisor" and code and b.invite_code != code:
        raise http(403, "Supervisor accounts need an invite code from your university.")
    email = b.email.lower()
    if db.scalar(select(User.id).where(User.email == email)):
        raise http(409, "There is already an account with this email. Try signing in instead.")
    u = User(name=b.name.strip(), email=email, password_hash=hash_password(b.password), kind=b.kind)
    db.add(u)
    db.flush()
    return tokens(u)


@router.post("/auth/login", response_model=TokensOut, tags=["auth"])
def login(b: LoginIn, db: Session = Depends(get_db, scope="function")):
    u = db.scalar(select(User).where(User.email == b.email.lower()))
    if not u or not verify_password(b.password, u.password_hash):
        raise http(401, "That email and password don't match. Please check them and try again.")
    return tokens(u)


class RefreshIn(BaseModel):
    refresh_token: str


@router.post("/auth/refresh", response_model=TokensOut, tags=["auth"])
def refresh(b: RefreshIn, db: Session = Depends(get_db, scope="function")):
    try:
        u = db.get(User, read_token(b.refresh_token, "refresh"))
    except jwt.PyJWTError:
        u = None
    if not u:
        raise http(401, "Your session has ended. Please sign in again.")
    return tokens(u)


@router.get("/me", response_model=UserOut, tags=["auth"])
def me(u: User = Depends(current_user)):
    return UserOut(id=u.id, name=u.name, email=u.email, kind=u.kind)


# ---------- projects and team ----------
class ProjectIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str = ""
    start_date: dt.date
    deadline: dt.date
    min_task_count: int = Field(6, ge=1, le=100)
    team_name: Optional[str] = Field(None, max_length=120)

    @model_validator(mode="after")
    def _dates(self):
        if self.deadline < self.start_date:
            raise ValueError("The deadline can't be before the start date.")
        return self


class ProjectOut(BaseModel):
    id: int
    title: str
    description: str
    start_date: dt.date
    deadline: dt.date
    status: str
    min_task_count: int
    team_id: int
    my_role: Optional[str] = None


def project_out(p: Project, role: Optional[str] = None) -> ProjectOut:
    return ProjectOut(id=p.id, title=p.title, description=p.description, start_date=p.start_date,
                      deadline=p.deadline, status=p.status, min_task_count=p.min_task_count,
                      team_id=p.team.id, my_role=role)


@router.post("/projects", status_code=201, tags=["projects"])
def create_project(b: ProjectIn, u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):

    from app.models import Team, Membership
    p = Project(supervisor_id=u.id, title=b.title, description=b.description, start_date=b.start_date,
                deadline=b.deadline, min_task_count=b.min_task_count)
    db.add(p); db.flush()
    import secrets, string
    _code = ''.join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(6))
    t = Team(project_id=p.id, name=b.title)
    db.add(t); db.flush()
    try:
        t.join_code = _code
        db.flush()
    except Exception:
        pass
    db.add(Membership(team_id=t.id, user_id=u.id, role="leader", capacity=10))
    db.commit(); db.refresh(p)
    try:
        return ProjectOut.model_validate(p)
    except Exception:
        return {"id": p.id, "title": p.title, "description": p.description, "start_date": str(p.start_date), "deadline": str(p.deadline), "status": p.status, "min_task_count": p.min_task_count, "team_id": t.id, "my_role": "leader"}

@router.get("/projects", response_model=list[ProjectOut], tags=["projects"])
def list_projects(u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    if u.kind == "supervisor":
        ps = db.scalars(select(Project).where(Project.supervisor_id == u.id).order_by(Project.id)).all()
        return [project_out(p) for p in ps]
    rows = db.execute(select(Project, Membership.role).join(Team, Team.project_id == Project.id)
                      .join(Membership, Membership.team_id == Team.id).where(Membership.user_id == u.id)
                      .order_by(Project.id)).all()
    return [project_out(p, r) for p, r in rows]


@router.get("/projects/{pid}", response_model=ProjectOut, tags=["projects"])
def get_project(pid: int, u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    p = sv.get_project(db, pid)
    m = sv.access(db, u, p)
    return project_out(p, m.role if m else None)


@router.post("/projects/{pid}/close", response_model=ProjectOut, tags=["projects"])
def close_project(pid: int, u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    p = sv.get_project(db, pid, lock=True)
    sv.access(db, u, p)
    if u.kind != "supervisor":
        raise http(403, "Only the supervisor can close a project.")
    p.status = "closed"
    return project_out(p)


class MemberOut(BaseModel):
    id: int
    user_id: int
    name: str
    email: str
    role: str
    capacity: float
    joined_at: dt.datetime


def member_out(m: Membership) -> MemberOut:
    return MemberOut(id=m.id, user_id=m.user_id, name=m.user.name, email=m.user.email, role=m.role,
                     capacity=float(m.capacity), joined_at=m.joined_at)


class TeamOut(BaseModel):
    join_code: str | None = None
    team_id: int
    name: str
    members: list[MemberOut]


@router.get("/projects/{pid}/team", response_model=TeamOut, tags=["team"])
def get_team(pid: int, u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    p = sv.get_project(db, pid)
    sv.access(db, u, p)
    return TeamOut(team_id=p.team.id, name=p.team.name, join_code=getattr(p.team,'join_code',None), members=[member_out(m) for m in p.team.members])


class AddMemberIn(BaseModel):
    email: EmailStr
    role: Literal["leader", "member"]
    capacity: Decimal = Field(gt=0, le=168, decimal_places=2)


@router.post("/projects/{pid}/team/members", response_model=MemberOut, status_code=201, tags=["team"])
def add_member(pid: int, b: AddMemberIn, u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    p = sv.get_project(db, pid, lock=True)
    sv.access(db, u, p, write=True)
    if u.kind != "supervisor":
        raise http(403, "Only the supervisor can add people to the team.")
    stu = db.scalar(select(User).where(User.email == b.email.lower(), User.kind == "student"))
    if not stu:
        raise http(404, "We couldn't find a student account with that email. They need to register first.")
    team = p.team
    if len(team.members) >= sv.MAX_TEAM:
        raise http(409, f"A team can have at most {sv.MAX_TEAM} people, including the leader.")
    if any(m.user_id == stu.id for m in team.members):
        raise http(409, "This person is already in the team.")
    if b.role == "leader":
        if any(m.role == "leader" for m in team.members):
            raise http(409, "This team already has a leader.")
        if db.scalar(select(Membership.id).where(Membership.user_id == stu.id, Membership.role == "leader").limit(1)):
            raise http(409, "This student already leads another team, and a student can lead only one.")
    m = Membership(user_id=stu.id, team_id=team.id, role=b.role, capacity=b.capacity)
    db.add(m)
    db.flush()
    db.add(CapacityHistory(membership_id=m.id, capacity=b.capacity))
    db.refresh(team)
    sv.run_engine(db, p)  # fair shares change when the team changes
    return member_out(m)


class CapacityIn(BaseModel):
    capacity: Decimal = Field(gt=0, le=168, decimal_places=2)


@router.patch("/memberships/{mid}/capacity", response_model=MemberOut, tags=["team"])
def set_capacity(mid: int, b: CapacityIn, u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    m0 = db.get(Membership, mid)
    if not m0:
        raise http(404, "We couldn't find that team member.")
    p = sv.get_project(db, db.get(Team, m0.team_id).project_id, lock=True)
    me_ = sv.access(db, u, p, write=True)
    if not (u.kind == "supervisor" or (me_ and me_.id == mid)):
        raise http(403, "Only the person themselves or the supervisor can change weekly hours.")
    db.refresh(m0)
    m0.capacity = b.capacity
    db.add(CapacityHistory(membership_id=mid, capacity=b.capacity))  # every change is kept with its date
    db.flush()
    sv.run_engine(db, p)
    return member_out(m0)


# ---------- tasks ----------
class TaskIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str = ""
    type: Literal["task", "other"] = "task"
    weight: Decimal = Field(gt=0, le=100, decimal_places=2)
    due_date: Optional[dt.date] = None
    assignee_id: int
    reviewer_id: Optional[int] = None


class TaskPatch(BaseModel):
    version: Optional[int] = None
    reason: Optional[str] = "edited by leader"
    title: Optional[str] = Field(None, min_length=1, max_length=200)
    description: Optional[str] = None
    due_date: Optional[dt.date] = None
    weight: Optional[Decimal] = Field(None, gt=0, le=100, decimal_places=2)
    assignee_id: Optional[int] = None
    reviewer_id: Optional[int] = None


class TaskOut(BaseModel):
    id: int
    project_id: int
    title: str
    description: str
    type: str
    weight: float
    due_date: Optional[dt.date]
    status: str
    assignee_id: int
    reviewer_id: Optional[int] = None
    version: Optional[int] = None
    confirmed_by: list[int]
    confirmations_needed: int


def task_out(db: Session, t: Task, n: int) -> TaskOut:
    cb = db.scalars(select(TaskConfirmation.membership_id).where(TaskConfirmation.task_id == t.id)).all()
    return TaskOut(id=t.id, project_id=t.project_id, title=t.title, description=t.description, type=t.type,
                   weight=float(t.weight), due_date=t.due_date, status=t.status, assignee_id=t.assignee_id,
                   reviewer_id=t.reviewer_id, version=t.version, confirmed_by=list(cb),
                   confirmations_needed=n // 2 + 1)


def _log(db, t, by, field, old, new, reason):
    db.add(ChangeLog(task_id=t.id, changed_by=by.id, field=field, old_value=str(old), new_value=str(new), reason=reason))


@router.post("/projects/{pid}/tasks", response_model=TaskOut, status_code=201, tags=["tasks"])
def create_task(pid: int, b: TaskIn, u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    p = sv.get_project(db, pid, lock=True)
    m = sv.access(db, u, p, write=False)  # any active member can suggest a task
    team = p.team
    if len(team.members) < sv.MIN_TEAM:
        raise http(409, f"The team needs at least {sv.MIN_TEAM} people before tasks can be planned.")
    assignee_id = b.assignee_id if b.assignee_id is not None else m.id
    reviewer = sv.resolve_people(team, assignee_id, b.reviewer_id)
    if sv.weight_total(db, p.id) + b.weight > 100:
        raise http(409, "The task weights would add up to more than 100 points. Lower this weight or adjust another task.")
    _status = "planned" if (m and m.role in ("leader", "co_leader")) else "proposed"
    t = Task(project_id=p.id, title=b.title, description=b.description, type=b.type, weight=b.weight,
             due_date=b.due_date, assignee_id=assignee_id, reviewer_id=reviewer, status=_status)
    db.add(t)
    db.flush()
    sv.run_engine(db, p)
    try:
        from app.models import Membership as _M
        for _m in db.query(_M).filter_by(team_id=team.id, status="active").all():
            if _m.role in ("leader", "co_leader") and _m.id != m.id:
                _notify(db, _m.user_id, "New task suggestion: " + t.title)
        db.commit()
    except Exception:
        pass
    return task_out(db, t, len(team.members))


@router.get("/projects/{pid}/tasks", response_model=list[TaskOut], tags=["tasks"])
def list_tasks(pid: int, u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    p = sv.get_project(db, pid)
    sv.access(db, u, p)
    ts = db.scalars(select(Task).where(Task.project_id == pid).order_by(Task.id)).all()
    return [task_out(db, t, len(p.team.members)) for t in ts]


@router.get("/tasks/{tid}", response_model=TaskOut, tags=["tasks"])
def get_task(tid: int, u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    t = db.get(Task, tid)
    if not t:
        raise http(404, "We couldn't find that task.")
    p = sv.get_project(db, t.project_id)
    sv.access(db, u, p)
    return task_out(db, t, len(p.team.members))


@router.post("/tasks/{tid}/confirm", response_model=TaskOut, tags=["tasks"])
def confirm_task(tid: int, u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    t, p = sv.locked_task(db, tid)
    m = sv.access(db, u, p, write=True)
    if not m:
        raise http(403, "Only team members can confirm tasks.")
    if t.status != "proposed":
        return task_out(db, t, len(p.team.members))
    # Leader / co-leader confirms a suggestion directly -> planned
    if m.role in ("leader", "co_leader"):
        t.status = "planned"
        t.version += 1
        db.flush()
        sv.run_engine(db, p)
        return task_out(db, t, len(p.team.members))
    # Members: keep the team-confirmation rule (> half)
    if not db.scalar(select(TaskConfirmation.id).where(TaskConfirmation.task_id == t.id,
                                                       TaskConfirmation.membership_id == m.id)):
        db.add(TaskConfirmation(task_id=t.id, membership_id=m.id))
        db.flush()
    n = len(p.team.members)
    if db.scalar(select(func.count()).select_from(TaskConfirmation).where(TaskConfirmation.task_id == t.id)) > n / 2:
        t.status = "planned"
        t.version += 1
        db.flush()
        sv.run_engine(db, p)
    return task_out(db, t, n)


@router.patch("/tasks/{tid}", response_model=TaskOut, tags=["tasks"])
def edit_task(tid: int, b: TaskPatch, u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    t, p = sv.locked_task(db, tid)
    m = sv.require_leader(sv.access(db, u, p, write=True))
    if b.version != t.version:
        raise http(409, "Someone else just changed this task. Reload the page to see the latest version, then try again.")
    if t.status == "done":
        raise http(409, "This task is finished, so it can't be changed any more.")
    new_w = b.weight if b.weight is not None else t.weight
    new_a = b.assignee_id if b.assignee_id is not None else t.assignee_id
    new_r = b.reviewer_id if b.reviewer_id is not None else t.reviewer_id
    sensitive = new_w != t.weight or new_a != t.assignee_id
    if sensitive and t.status in ("in_progress", "in_review"):
        raise http(409, "Work on this task has started, so its weight and assignee are locked unless the team confirms the change.")
    sv.resolve_people(p.team, new_a, new_r)
    if new_w != t.weight and sv.weight_total(db, p.id, exclude=t.id) + new_w > 100:
        raise http(409, "The task weights would add up to more than 100 points. Lower this weight or adjust another task.")
    changes = {}
    for f, new in (("title", b.title), ("description", b.description), ("due_date", b.due_date),
                   ("weight", new_w), ("assignee_id", new_a), ("reviewer_id", new_r)):
        old = getattr(t, f)
        if new is not None and new != old:
            changes[f] = (old, new)
    if not changes:
        raise http(422, "Nothing was changed.")
    for f, (old, new) in changes.items():
        _log(db, t, m, f, old, new, b.reason)
        setattr(t, f, new)
    if sensitive:  # the team must confirm the new numbers again
        db.execute(delete(TaskConfirmation).where(TaskConfirmation.task_id == t.id))
        t.status = "proposed"
    t.version += 1
    db.flush()
    sv.run_engine(db, p)
    try:
        for _m in p.team.members:
            if _m.id in (t.assignee_id, t.reviewer_id):
                _notify(db, _m.user_id, "Task planned: " + t.title)
        db.commit()
    except Exception:
        pass
    return task_out(db, t, len(p.team.members))


@router.get("/tasks/{tid}/changes", tags=["tasks"])
def task_changes(tid: int, u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    t = db.get(Task, tid)
    if not t:
        raise http(404, "We couldn't find that task.")
    sv.access(db, u, sv.get_project(db, t.project_id))
    rows = db.scalars(select(ChangeLog).where(ChangeLog.task_id == tid).order_by(ChangeLog.id)).all()
    return [{"id": r.id, "changed_by": r.changed_by, "field": r.field, "old_value": r.old_value,
             "new_value": r.new_value, "reason": r.reason, "at": r.at} for r in rows]


# ---------- change requests (weight/assignee after work started) ----------
class ChangeRequestIn(BaseModel):
    field: Literal["weight", "assignee_id"]
    new_value: str
    reason: str = Field(min_length=1)


class ChangeRequestOut(BaseModel):
    id: int
    task_id: int
    field: str
    new_value: str
    reason: str
    status: str
    confirmed_by: list[int]


def cr_out(db, c):
    cb = db.scalars(select(ChangeRequestConfirmation.membership_id).where(ChangeRequestConfirmation.request_id == c.id)).all()
    return ChangeRequestOut(id=c.id, task_id=c.task_id, field=c.field, new_value=c.new_value, reason=c.reason,
                            status=c.status, confirmed_by=list(cb))


def _parse(field: str, raw: str):
    try:
        v = Decimal(raw) if field == "weight" else int(raw)
    except Exception:
        raise http(422, f"That isn't a valid value for the {field.replace('_', ' ')}.")
    if field == "weight" and not (0 < v <= 100):
        raise http(422, "The weight must be above 0 and at most 100 points.")
    return v


@router.post("/tasks/{tid}/change-requests", response_model=ChangeRequestOut, status_code=201, tags=["tasks"])
def request_change(tid: int, b: ChangeRequestIn, u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    t, p = sv.locked_task(db, tid)
    m = sv.require_leader(sv.access(db, u, p, write=True))
    if t.status not in ("in_progress", "in_review"):
        raise http(409, "A team-confirmed change is only needed once work has started. Before that, edit the task directly.")
    v = _parse(b.field, b.new_value)
    sv.resolve_people(p.team, v if b.field == "assignee_id" else t.assignee_id, t.reviewer_id)
    c = ChangeRequest(task_id=t.id, field=b.field, new_value=str(v), reason=b.reason, requested_by=m.id)
    db.add(c)
    db.flush()
    return cr_out(db, c)


@router.post("/change-requests/{cid}/confirm", response_model=ChangeRequestOut, tags=["tasks"])
def confirm_change(cid: int, u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    c0 = db.get(ChangeRequest, cid)
    if not c0:
        raise http(404, "We couldn't find that change request.")
    t, p = sv.locked_task(db, c0.task_id)
    db.refresh(c0)
    m = sv.access(db, u, p, write=True)
    if not m:
        raise http(403, "Only team members can confirm changes.")
    if c0.status != "pending":
        return cr_out(db, c0)
    if not db.scalar(select(ChangeRequestConfirmation.id).where(ChangeRequestConfirmation.request_id == cid,
                                                                ChangeRequestConfirmation.membership_id == m.id)):
        db.add(ChangeRequestConfirmation(request_id=cid, membership_id=m.id))
        db.flush()
    n = len(p.team.members)
    if db.scalar(select(func.count()).select_from(ChangeRequestConfirmation).where(
            ChangeRequestConfirmation.request_id == cid)) > n / 2:
        if t.status not in ("in_progress", "in_review"):
            raise http(409, "This task is no longer in progress, so the change can't be applied.")
        v = _parse(c0.field, c0.new_value)
        a = v if c0.field == "assignee_id" else t.assignee_id
        sv.resolve_people(p.team, a, t.reviewer_id)
        if c0.field == "weight" and sv.weight_total(db, p.id, exclude=t.id) + v > 100:
            raise http(409, "The task weights would add up to more than 100 points. Lower this weight or adjust another task.")
        leader = next(x for x in p.team.members if x.id == c0.requested_by)
        _log(db, t, leader, c0.field, getattr(t, c0.field), v, f"{c0.reason} (team confirmed)")
        setattr(t, c0.field, v)
        t.version += 1
        c0.status = "applied"
        db.flush()
        sv.run_engine(db, p)
    return cr_out(db, c0)


# ---------- working on tasks ----------
class WorkLogIn(BaseModel):
    date: dt.date
    description: str = Field(min_length=1)
    hours: Decimal = Field(gt=0, le=24, decimal_places=2)
    evidence_type: Optional[Literal["file", "link", "note"]] = None
    evidence_ref: Optional[str] = None

    @model_validator(mode="after")
    def _ev(self):
        if self.evidence_type in ("link", "note") and not (self.evidence_ref or "").strip():
            raise ValueError("Please paste the link or write the short note you want to attach.")
        if self.evidence_type == "link" and not re.match(r"^https?://", self.evidence_ref or ""):
            raise ValueError("A link must start with http:// or https://.")
        if self.evidence_type == "file" and self.evidence_ref:
            raise ValueError("Attach files with the upload button after saving the entry.")
        return self


class WorkLogOut(BaseModel):
    id: int
    task_id: int
    date: dt.date
    description: str
    hours: float
    evidence_type: Optional[str]
    evidence_ref: Optional[str]
    file_ids: list[int]


def wl_out(db, w):
    from app.models import EvidenceFile as _EF
    _files = db.query(_EF).filter_by(work_log_id=w.id).all()
    return WorkLogOut(id=w.id, task_id=w.task_id, date=w.date, description=w.description, hours=float(w.hours),
                      evidence_type=w.evidence_type, evidence_ref=w.evidence_ref,
                      file_ids=list(db.scalars(select(EvidenceFile.id).where(EvidenceFile.work_log_id == w.id)).all()))


def _assignee(m: Optional[Membership], t: Task) -> Membership:
    if not m or m.id != t.assignee_id:
        raise http(403, "Only the person this task is assigned to can do this.")
    return m


@router.post("/tasks/{tid}/start", response_model=TaskOut, tags=["work"])
def start_task(tid: int, u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    t, p = sv.locked_task(db, tid)
    _assignee(sv.access(db, u, p, write=True), t)
    if t.status != "planned":
        raise http(409, "This task can't be started: it is not in the Planned stage.")
    t.status, t.started_at = "in_progress", now()
    t.version += 1
    db.flush()
    try:
        _a = next((x for x in p.team.members if x.id == t.assignee_id), None)
        if _a: _notify(db, _a.user_id, "Task started: " + t.title)
        db.commit()
    except Exception:
        pass
    sv.run_engine(db, p)
    try:
        for _m in p.team.members:
            if _m.id in (t.assignee_id, t.reviewer_id):
                _notify(db, _m.user_id, "Task planned: " + t.title)
        db.commit()
    except Exception:
        pass
    return task_out(db, t, len(p.team.members))


@router.post("/tasks/{tid}/work-logs", response_model=WorkLogOut, status_code=201, tags=["work"])
def add_work_log(tid: int, b: WorkLogIn, u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    t, p = sv.locked_task(db, tid)
    m = _assignee(sv.access(db, u, p, write=True), t)
    if t.status != "in_progress":
        raise http(409, "Work can only be logged while the task is in progress.")
    w = WorkLog(task_id=t.id, membership_id=m.id, date=b.date, description=b.description, hours=b.hours,
                evidence_type=b.evidence_type, evidence_ref=(b.evidence_ref or "").strip() or None)
    db.add(w)
    db.flush()
    try:
        targets = set()
        if t.reviewer_id:
            targets.add(t.reviewer_id)
        else:
            for _m in p.team.members:
                if _m.role in ("leader", "co_leader"):
                    targets.add(_m.id)
        for mid in targets:
            _m = next((x for x in p.team.members if x.id == mid), None)
            if _m: _notify(db, _m.user_id, "Work logged on: " + t.title)
        db.commit()
    except Exception:
        pass
    return wl_out(db, w)


@router.get("/tasks/{tid}/work-logs", response_model=list[WorkLogOut], tags=["work"])
def list_work_logs(tid: int, u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    t = db.get(Task, tid)
    if not t:
        raise http(404, "We couldn't find that task.")
    sv.access(db, u, sv.get_project(db, t.project_id))
    return [wl_out(db, w) for w in db.scalars(select(WorkLog).where(WorkLog.task_id == tid).order_by(WorkLog.id))]


def sniff(data: bytes, mime: str) -> bool:
    """Do not trust the client's content type: check the file's first bytes."""
    if mime == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if mime == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if mime == "image/webp":
        return data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if mime == "application/pdf":
        return data.startswith(b"%PDF-")
    if mime == "text/plain":
        try:
            data.decode("utf-8")
            return b"\x00" not in data
        except UnicodeDecodeError:
            return False
    return False


@router.post("/work-logs/{wid}/evidence", response_model=WorkLogOut, status_code=201, tags=["work"])
def upload_evidence(wid: int, file: UploadFile = File(...), u: User = Depends(current_user),
                    db: Session = Depends(get_db, scope="function")):
    s = get_settings()
    w = db.get(WorkLog, wid)
    if not w:
        raise http(404, "We couldn't find that work entry.")
    t = db.get(Task, w.task_id)
    p = sv.get_project(db, t.project_id)
    m = sv.access(db, u, p, write=True)
    if not m or m.id != w.membership_id:
        raise http(403, "Only the person who wrote this entry can attach evidence to it.")
    mime = (file.content_type or "").lower()
    if mime not in s.allowed_mime:
        raise http(415, "That file type isn't allowed. You can upload images (PNG, JPG, WEBP), PDF files or plain text.")
    data = file.file.read(s.max_upload_mb * 1024 * 1024 + 1)
    if len(data) > s.max_upload_mb * 1024 * 1024:
        raise http(413, f"That file is too large. The limit is {s.max_upload_mb} MB.")
    if not sniff(data, mime):
        raise http(415, "That file doesn't look like the type it claims to be, so it was not saved.")
    folder = Path(s.upload_dir) / str(p.id)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / uuid.uuid4().hex  # never use the client's file name on disk
    path.write_bytes(data)
    db.add(EvidenceFile(work_log_id=w.id, path=str(path), original_name=Path(file.filename or "file").name[:255],
                        mime=mime, size=len(data)))
    if w.evidence_type is None:
        w.evidence_type = "file"
    db.flush()
    return wl_out(db, w)


@router.get("/evidence/{fid}", tags=["work"])
def download_evidence(fid: int, u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    f = db.get(EvidenceFile, fid)
    if not f:
        raise http(404, "We couldn't find that file.")
    t = db.get(Task, db.get(WorkLog, f.work_log_id).task_id)
    sv.access(db, u, sv.get_project(db, t.project_id))
    return FileResponse(f.path, media_type=f.mime, filename=f.original_name,
                        headers={"X-Content-Type-Options": "nosniff"})


@router.post("/tasks/{tid}/submit", response_model=TaskOut, tags=["work"])
def submit_task(tid: int, u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    t, p = sv.locked_task(db, tid)
    _assignee(sv.access(db, u, p, write=True), t)
    if t.status != "in_progress":
        raise http(409, "Only a task that is in progress can be submitted.")
    logs = db.scalars(select(WorkLog).where(WorkLog.task_id == t.id)).all()
    has_file = db.scalar(select(EvidenceFile.id).join(WorkLog, WorkLog.id == EvidenceFile.work_log_id)
                         .where(WorkLog.task_id == t.id).limit(1))
    if not has_file and not any(w.evidence_type in ("link", "note") and w.evidence_ref for w in logs):
        raise http(422, "Add at least one piece of evidence (a file, a link or a short note) before submitting.")
    t.status, t.submitted_at = "in_review", now()
    t.version += 1
    reviewer = next((x for x in p.team.members if x.id == t.reviewer_id), None)
    if reviewer:
        if reviewer: sv.notify(db, reviewer.user_id, f"Task submitted for review: {t.title}")
    else:
        for _m in p.team.members:
            if _m.role in ("leader", "co_leader"):
                sv.notify(db, _m.user_id, f"Task submitted (no reviewer, marked done): {t.title}")
                break
    db.flush()
    sv.run_engine(db, p)
    try:
        for _m in p.team.members:
            if _m.id in (t.assignee_id, t.reviewer_id):
                _notify(db, _m.user_id, "Task planned: " + t.title)
        db.commit()
    except Exception:
        pass
    return task_out(db, t, len(p.team.members))


class ReviewIn(BaseModel):
    decision: Literal["approved", "rejected"]
    comment: str = ""

    @model_validator(mode="after")
    def _c(self):
        if self.decision == "rejected" and not self.comment.strip():
            raise ValueError("Please say why the work was rejected so the team member knows what to fix.")
        return self


@router.post("/tasks/{tid}/review", response_model=TaskOut, tags=["work"])
def review_task(tid: int, b: ReviewIn, u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    t, p = sv.locked_task(db, tid)
    m = sv.access(db, u, p, write=True)
    if not m or m.id != t.reviewer_id:
        raise http(403, "Only the reviewer chosen for this task can review it. Nobody reviews their own work.")
    if t.status != "in_review":
        raise http(409, "This task isn't waiting for a review.")
    db.add(Review(task_id=t.id, reviewer_id=m.id, decision=b.decision, comment=b.comment))
    if b.decision == "approved":
        t.status, t.completed_at = "done", now()  # only reviewed work counts as Done
    else:
        t.status = "in_progress"
    t.version += 1
    assignee = next(x for x in p.team.members if x.id == t.assignee_id)
    sv.notify(db, assignee.user_id, f"Review decision on '{t.title}': {b.decision}" + (f" ({b.comment})" if b.comment else ""))
    db.flush()
    sv.run_engine(db, p)
    try:
        for _m in p.team.members:
            if _m.id in (t.assignee_id, t.reviewer_id):
                _notify(db, _m.user_id, "Task planned: " + t.title)
        db.commit()
    except Exception:
        pass
    return task_out(db, t, len(p.team.members))


# ---------- fairness, alerts, rebalance ----------
class ShareOut(BaseModel):
    member_id: int
    name: str
    fair_share: float
    actual_share: float
    gap: float
    level: str


class AlertOut(BaseModel):
    id: int
    member_id: int
    level: str
    gap: float
    status: str
    created_at: dt.datetime


class SuggestionOut(BaseModel):
    id: int
    task_id: int
    task_title: str
    from_member: int
    to_member: int
    status: str


class FairnessOut(BaseModel):
    held: bool
    reason: Optional[str]
    shares: list[ShareOut]
    open_alerts: list[AlertOut]
    suggestion: Optional[SuggestionOut]


def _alert_out(a: Alert) -> AlertOut:
    return AlertOut(id=a.id, member_id=a.membership_id, level=a.level, gap=float(a.gap), status=a.status,
                    created_at=a.created_at)


def _sug_out(db, r: RebalanceSuggestion) -> SuggestionOut:
    return SuggestionOut(id=r.id, task_id=r.task_id, task_title=db.get(Task, r.task_id).title,
                         from_member=r.from_member, to_member=r.to_member, status=r.status)


@router.get("/projects/{pid}/fairness", response_model=FairnessOut, tags=["fairness"])
def fairness(pid: int, u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    p = sv.get_project(db, pid)
    sv.access(db, u, p)
    res = sv.compute(db, p)
    if res is None:
        return FairnessOut(held=True, reason="no team yet", shares=[], open_alerts=[], suggestion=None)
    names = {m.id: m.user.name for m in p.team.members}
    ids = list(names)
    alerts = db.scalars(select(Alert).where(Alert.membership_id.in_(ids), Alert.status == "open")
                        .order_by(Alert.id)).all()
    sug = db.scalar(select(RebalanceSuggestion).join(Task, Task.id == RebalanceSuggestion.task_id)
                    .where(Task.project_id == pid, RebalanceSuggestion.status == "pending").limit(1))
    return FairnessOut(
        held=res.held, reason=res.reason,
        shares=[ShareOut(member_id=int(s.member_id), name=names[int(s.member_id)], fair_share=round(float(s.fair_share), 2),
                         actual_share=round(float(s.actual_share), 2), gap=round(float(s.gap), 2), level=s.level)
                for s in res.shares],
        open_alerts=[_alert_out(a) for a in alerts], suggestion=_sug_out(db, sug) if sug else None)


@router.get("/projects/{pid}/alerts", response_model=list[AlertOut], tags=["fairness"])
def alerts(pid: int, u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    p = sv.get_project(db, pid)
    sv.access(db, u, p)
    ids = [m.id for m in p.team.members]
    return [_alert_out(a) for a in db.scalars(select(Alert).where(Alert.membership_id.in_(ids)).order_by(Alert.id))]


def _suggestion(db, sid: int):
    r0 = db.get(RebalanceSuggestion, sid)
    if not r0:
        raise http(404, "We couldn't find that suggestion.")
    t0 = db.get(Task, r0.task_id)
    p = sv.get_project(db, t0.project_id, lock=True)
    db.refresh(r0)
    return r0, p


@router.post("/rebalance/{sid}/accept", response_model=SuggestionOut, tags=["fairness"])
def accept_rebalance(sid: int, u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    r, p = _suggestion(db, sid)
    m = sv.require_leader(sv.access(db, u, p, write=True))
    if r.status != "pending":
        raise http(409, "This suggestion is no longer available. Someone may have already answered it.")
    t = db.get(Task, r.task_id)
    db.refresh(t)
    if t.assignee_id != r.from_member or t.status != "planned":
        r.status = "superseded"
        db.flush()
        raise http(409, "This task has changed since the suggestion was made, so it can't be moved any more.")
    _log(db, t, m, "assignee_id", t.assignee_id, r.to_member, "rebalance suggestion accepted")
    t.assignee_id = r.to_member
    if t.reviewer_id == r.to_member:  # nobody reviews their own work
        alt = next(x for x in p.team.members if x.id != r.to_member and x.role == "leader") if \
            next(x for x in p.team.members if x.id == r.to_member).role != "leader" else \
            next(x for x in p.team.members if x.id != r.to_member)
        _log(db, t, m, "reviewer_id", t.reviewer_id, alt.id, "reviewer would have been the new assignee")
        t.reviewer_id = alt.id
    t.version += 1
    r.status = "accepted"
    db.flush()
    sv.run_engine(db, p)
    return _sug_out(db, r)


@router.post("/rebalance/{sid}/reject", response_model=SuggestionOut, tags=["fairness"])
def reject_rebalance(sid: int, u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    r, p = _suggestion(db, sid)
    sv.require_leader(sv.access(db, u, p, write=True))
    if r.status != "pending":
        raise http(409, "This suggestion is no longer available. Someone may have already answered it.")
    r.status = "rejected"
    db.flush()
    sv.run_engine(db, p)
    return _sug_out(db, r)


# ---------- notifications ----------
class NotificationOut(BaseModel):
    id: int
    message: str
    created_at: dt.datetime
    read: bool


@router.get("/notifications", response_model=list[NotificationOut], tags=["notifications"])
def notifications(u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    rows = db.scalars(select(Notification).where(Notification.user_id == u.id).order_by(Notification.id.desc()).limit(100))
    return [NotificationOut(id=n.id, message=n.message, created_at=n.created_at, read=n.read) for n in rows]


@router.post("/notifications/{nid}/read", response_model=NotificationOut, tags=["notifications"])
def mark_read(nid: int, u: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    n = db.get(Notification, nid)
    if not n or n.user_id != u.id:
        raise http(404, "We couldn't find that notification.")
    n.read = True
    return NotificationOut(id=n.id, message=n.message, created_at=n.created_at, read=n.read)


@router.post("/projects/{project_id}/team/leader")
def promote_leader(project_id: int, body: dict, db: Session = Depends(get_db), user=Depends(current_user)):
    from app.models import Team, Membership
    t = db.query(Team).filter_by(project_id=project_id).first()
    if not t:
        raise http(404, "Team not found.")
    me = db.query(Membership).filter_by(team_id=t.id, user_id=user.id, status="active").first()
    if not me or me.role != "leader":
        raise http(403, "Only a team leader can make someone a leader.")
    uid = body.get("user_id")
    if not uid:
        raise http(400, "Please choose the member.")
    target = db.query(Membership).filter_by(team_id=t.id, id=int(uid), status="active").first()
    if not target:
        target = db.query(Membership).filter_by(team_id=t.id, user_id=int(uid), status="active").first()
    if not target:
        raise http(404, "Member not found.")
    target.role = "leader"   # keep existing leaders as leaders
    db.commit()
    return {"ok": True, "message": "Member is now a leader."}


@router.delete("/projects/{project_id}/team/members/{member_id}")
def remove_team_member(project_id: int, member_id: int, db: Session = Depends(get_db), user=Depends(current_user)):
    from app.models import Team, Membership
    t = db.query(Team).filter_by(project_id=project_id).first()
    if not t:
        raise http(404, "Team not found.")
    me = db.query(Membership).filter_by(team_id=t.id, user_id=user.id, status="active").first()
    if not me or me.role != "leader":
        raise http(403, "Only the team leader can remove a member.")
    target = db.query(Membership).filter_by(team_id=t.id, id=int(member_id), status="active").first()
    if not target:
        target = db.query(Membership).filter_by(team_id=t.id, user_id=int(member_id), status="active").first()
    if not target:
        raise http(404, "Member not found.")
    if target.id == me.id:
        raise http(400, "You cannot remove yourself. Leave the team instead.")
    if target.role == "leader":
        leaders = db.query(Membership).filter_by(team_id=t.id, role="leader", status="active").all()
        if len(leaders) <= 1:
            raise http(400, "There must be at least one leader in the team.")
    target.status = "removed"
    db.commit()
    return {"ok": True, "message": "Member removed."}


@router.post("/projects/{project_id}/team/leave")
def leave_team(project_id: int, db: Session = Depends(get_db), user=Depends(current_user)):
    from app.models import Team, Membership
    t = db.query(Team).filter_by(project_id=project_id).first()
    if not t:
        raise http(404, "Team not found.")
    me = db.query(Membership).filter_by(team_id=t.id, user_id=user.id, status="active").first()
    if not me:
        raise http(400, "You are not in this team.")
    if me.role == "leader":
        leaders = db.query(Membership).filter_by(team_id=t.id, role="leader", status="active").all()
        if len(leaders) <= 1:
            raise http(400, "You are the only leader. Promote someone else first.")
    me.status = "left"
    db.commit()
    return {"ok": True, "message": "You left the team."}

@router.get("/projects/{project_id}/team")
def get_team(project_id: int, db: Session = Depends(get_db), user=Depends(current_user)):
    rows = services.team_members(db, project_id, user.id)
    return {"members": [{"id": m.user_id, "name": m.user.name if hasattr(m, "user") else str(m.user_id),
                         "role": m.role, "status": m.status, "capacity": m.capacity} for m in rows]}


@router.post("/projects/{project_id}/team/invite")
def invite_member(project_id: int, body: dict, db: Session = Depends(get_db), user=Depends(current_user)):
    from app.models import Team, Membership, User, Notification
    email = (body.get("email") or "").strip().lower()
    if not email:
        raise http(400, "Please write the email of the person you want to invite.")
    t = db.query(Team).filter_by(project_id=project_id).first()
    if not t:
        raise http(404, "Team not found.")
    me = db.query(Membership).filter_by(team_id=t.id, user_id=user.id, status="active").first()
    if not me or me.role not in ("leader", "co_leader"):
        raise http(403, "Only a team leader can invite members.")
    target = db.query(User).filter(User.email == email).first()
    if not target:
        raise http(400, "That email is not registered yet. Ask your teammate to sign up first.")
    if target.id == user.id:
        raise http(400, "You are already in the team.")
    active = db.query(Membership).filter_by(team_id=t.id, status="active").count()
    pending = db.query(Membership).filter_by(team_id=t.id, status="invited").count()
    if active + pending >= 6:
        raise http(400, "A team can have at most 6 people.")
    existing = db.query(Membership).filter_by(team_id=t.id, user_id=target.id).first()
    if existing and existing.status in ("active", "invited"):
        raise http(400, "This person is already in the team or already invited.")
    if existing:
        existing.status = "invited"; existing.role = "member"
    else:
        db.add(Membership(team_id=t.id, user_id=target.id, role="member", status="invited", capacity=10))
    _notify(db, target.id, f"You are invited to join project {project_id}.")
    db.commit()
    return {"ok": True, "message": "Invitation sent."}


@router.post("/projects/{project_id}/team/accept")
def accept_invite(project_id: int, db: Session = Depends(get_db), user=Depends(current_user)):
    services.accept_invite(db, project_id, user.id)
    return {"ok": True, "message": "You joined the team."}


@router.post("/projects/{project_id}/team/decline")
def decline_invite(project_id: int, db: Session = Depends(get_db), user=Depends(current_user)):
    services.decline_invite(db, project_id, user.id)
    return {"ok": True, "message": "Invitation declined."}


@router.post("/projects/{project_id}/team/coleader")
def add_co_leader(project_id: int, body: dict, db: Session = Depends(get_db), user=Depends(current_user)):
    from app.models import Team, Membership
    t = db.query(Team).filter_by(project_id=project_id).first()
    if not t:
        raise http(404, "Team not found.")
    me = db.query(Membership).filter_by(team_id=t.id, user_id=user.id, status="active").first()
    if not me or me.role != "leader":
        raise http(403, "Only the leader can add a co-leader.")
    uid = body.get("user_id")
    if not uid:
        raise http(400, "Please choose the member.")
    target = db.query(Membership).filter_by(team_id=t.id, id=int(uid), status="active").first()
    if not target:
        target = db.query(Membership).filter_by(team_id=t.id, user_id=int(uid), status="active").first()
    if not target:
        raise http(404, "Member not found.")
    if target.role == "leader":
        raise http(400, "This person is already the leader.")
    target.role = "co_leader"
    db.commit()
    return {"ok": True, "message": "Co-leader added."}


@router.get("/tasks/{task_id}/timeline")
def task_timeline(task_id: int, db: Session = Depends(get_db), user=Depends(current_user)):
    from app.models import Task, WorkLog, Evidence, Review, ChangeLog, Team, Membership
    t = db.get(Task, task_id)
    if not t:
        raise HTTPException(404, "Task not found.")
    team = db.query(Team).filter_by(project_id=t.project_id).first()
    m = db.query(Membership).filter_by(team_id=team.id, user_id=user.id, status='active').first()
    if not m:
        raise HTTPException(404, "Task not found.")
    events = []
    for w in db.query(WorkLog).filter_by(task_id=task_id).all():
        events.append({"at": w.created_at.isoformat() if getattr(w,'created_at',None) else "",
                       "kind": "work_log", "by": w.user_id, "text": w.description or "Work logged"})
    for e in db.query(Evidence).filter_by(task_id=task_id).all():
        events.append({"at": e.created_at.isoformat() if getattr(e,'created_at',None) else "",
                       "kind": "evidence", "by": e.uploaded_by if hasattr(e,'uploaded_by') else None,
                       "text": f"Evidence added ({getattr(e,'kind','file')})"})
    for r in db.query(Review).filter_by(task_id=task_id).all():
        events.append({"at": r.created_at.isoformat() if getattr(r,'created_at',None) else "",
                       "kind": "review", "by": r.reviewer_id,
                       "text": ("Approved" if getattr(r,'decision','')=='approved' else "Changes requested") + (": "+r.comment if getattr(r,'comment',None) else "")})
    for c in db.query(ChangeLog).filter_by(project_id=t.project_id).all():
        events.append({"at": c.created_at.isoformat() if getattr(c,'created_at',None) else "",
                       "kind": "change", "by": c.actor_id, "text": f"{c.field}: {c.old_value} -> {c.new_value}"})
    events.sort(key=lambda x: x["at"])
    return {"task": {"id": t.id, "title": t.title, "status": t.status, "weight": t.weight,
                     "assignee_id": getattr(t,'assignee_id',None), "reviewer_id": getattr(t,'reviewer_id',None)},
            "events": events}


@router.get("/dev/overview")
def dev_overview(db: Session = Depends(get_db), user=Depends(current_user)):
    if user.email != 'dev@fairshare.local':
        raise HTTPException(403, "This page is for the developer account only.")
    from app.models import User, Project, Team, Membership, Task, WorkLog, Evidence, Notification
    users = db.query(User).all()
    projects = db.query(Project).all()
    teams = db.query(Team).all()
    memberships = db.query(Membership).all()
    tasks = db.query(Task).all()
    logs = db.query(WorkLog).all()
    evidence = db.query(Evidence).all()
    return {
        "users": [{"id": u.id, "name": u.name, "email": u.email, "kind": getattr(u, "kind", "student")} for u in users],
        "projects": [{"id": p.id, "title": p.title, "status": getattr(p, "status", "")} for p in projects],
        "teams": [{"id": t.id, "project_id": t.project_id, "name": getattr(t, "name", "")} for t in teams],
        "memberships": [{"team_id": m.team_id, "user_id": m.user_id, "role": m.role, "status": m.status, "capacity": float(m.capacity or 0)} for m in memberships],
        "tasks": [{"id": t.id, "project_id": t.project_id, "title": t.title, "weight": t.weight, "status": t.status, "assignee_id": getattr(t, "assignee_id", None)} for t in tasks],
        "work_logs": [{"id": w.id, "task_id": w.task_id, "description": getattr(w, "description", ""), "hours": getattr(w, "hours", None)} for w in logs],
        "evidence_count": len(evidence),
    }


@router.patch("/projects/{project_id}/team/members/{member_id}/capacity")
def update_capacity(project_id: int, member_id: int, body: dict, db: Session = Depends(get_db), user=Depends(current_user)):
    from app.models import Team, Membership
    t = db.query(Team).filter_by(project_id=project_id).first()
    actor = db.query(Membership).filter_by(team_id=t.id, user_id=user.id, status='active').first()
    if not actor or actor.role != 'leader':
        raise HTTPException(403, "Only the team leader can change hours.")
    target = db.query(Membership).filter_by(team_id=t.id, user_id=member_id, status='active').first()
    if not target:
        raise HTTPException(404, "Member not found.")
    val = float(body.get("capacity") or 0)
    if not (1 <= val <= 40):
        raise HTTPException(400, "Hours must be between 1 and 40 per week.")
    target.capacity = val
    db.commit()
    return {"ok": True, "capacity": val}


@router.get("/projects/{project_id}/team/code")
def team_code(project_id: int, db: Session = Depends(get_db), user=Depends(current_user)):
    from app.models import Team, Membership
    t = db.query(Team).filter_by(project_id=project_id).first()
    if not t:
        raise HTTPException(404, "Team not found.")
    m = db.query(Membership).filter_by(team_id=t.id, user_id=user.id).first()
    if not m:
        raise HTTPException(404, "Team not found.")
    if not getattr(t, "join_code", None):
        import secrets, string
        t.join_code = ''.join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(6))
        db.commit()
    return {"code": t.join_code}


@router.get("/me/groups")
def my_groups(db: Session = Depends(get_db), user=Depends(current_user)):
    from app.models import Membership, Team, Project
    rows = (db.query(Membership, Team, Project)
              .join(Team, Team.id == Membership.team_id)
              .join(Project, Project.id == Team.project_id)
              .filter(Membership.user_id == user.id, Membership.status == "active")
              .all())
    return {"groups": [{"project_id": p.id, "title": p.title, "team_id": t.id,
                        "role": m.role, "code": getattr(t, "join_code", None)} for m, t, p in rows]}


@router.delete("/projects/{project_id}")
def delete_project(project_id: int, db: Session = Depends(get_db), user=Depends(current_user)):
    from app.models import Project, Team, Membership, Task, WorkLog, EvidenceFile, Notification
    p = db.get(Project, project_id)
    if not p:
        raise HTTPException(404, "Group not found.")
    t = db.query(Team).filter_by(project_id=project_id).first()
    if t:
        m = db.query(Membership).filter_by(team_id=t.id, user_id=user.id, status="active").first()
        if not m or m.role != "leader":
            raise HTTPException(403, "Only the team leader can delete this group.")
    # delete dependent rows
    task_ids = [x.id for x in db.query(Task).filter_by(project_id=project_id).all()]
    if task_ids:
        db.query(WorkLog).filter(WorkLog.task_id.in_(task_ids)).delete(synchronize_session=False)
        db.query(EvidenceFile).filter(EvidenceFile.task_id.in_(task_ids)).delete(synchronize_session=False)
        db.query(Task).filter(Task.id.in_(task_ids)).delete(synchronize_session=False)
    if t:
        db.query(Membership).filter_by(team_id=t.id).delete(synchronize_session=False)
        db.delete(t)
    db.delete(p)
    db.commit()
    return {"ok": True, "message": "Group deleted."}


@router.post("/teams/join")
def join_by_code(body: dict, db: Session = Depends(get_db), user=Depends(current_user)):
    from app.models import Team, Membership
    code = (body.get("code") or "").strip().upper()
    if len(code) < 4:
        raise http(400, "Please write the full team code.")
    t = db.query(Team).filter(func.upper(Team.join_code) == code).first()
    if not t:
        raise http(400, "That team code was not found. Check the letters and try again.")
    active = db.query(Membership).filter_by(team_id=t.id, status="active").count()
    if active >= 6:
        raise http(400, "This team is full (6 people max).")
    existing = db.query(Membership).filter_by(team_id=t.id, user_id=user.id).first()
    if existing and existing.status == "active":
        raise http(400, "You are already in this team.")
    if existing:
        existing.status = "active"; existing.role = "member"
    else:
        db.add(Membership(team_id=t.id, user_id=user.id, role="member", status="active", capacity=10))
    db.commit()
    return {"ok": True, "project_id": t.project_id, "message": "You joined the team as a member."}


@router.delete("/tasks/{task_id}")
def delete_task_route(task_id: int, db: Session = Depends(get_db), user=Depends(current_user)):
    from app.models import Task, Team, Membership, WorkLog, EvidenceFile
    t = db.get(Task, task_id)
    if not t:
        raise http(404, "Task not found.")
    team = db.query(Team).filter_by(project_id=t.project_id).first()
    actor = db.query(Membership).filter_by(team_id=team.id, user_id=user.id, status="active").first()
    if not actor or actor.role not in ("leader", "co_leader"):
        raise http(403, "Only the team leader can remove tasks.")
    logs = db.query(WorkLog).filter_by(task_id=task_id).all()
    log_ids = [w.id for w in logs]
    if log_ids:
        db.query(EvidenceFile).filter(EvidenceFile.work_log_id.in_(log_ids)).delete(synchronize_session=False)
        db.query(WorkLog).filter(WorkLog.id.in_(log_ids)).delete(synchronize_session=False)
    db.delete(t); db.commit()
    return {"ok": True, "message": "Task removed."}



@router.post("/tasks/{task_id}/reopen")
def reopen_task(task_id: int, db: Session = Depends(get_db), user=Depends(current_user)):
    from app.models import Task, Team, Membership
    t = db.get(Task, task_id)
    if not t:
        raise http(404, "Task not found.")
    team = db.query(Team).filter_by(project_id=t.project_id).first()
    actor = db.query(Membership).filter_by(team_id=team.id, user_id=user.id, status="active").first()
    if not actor:
        raise http(403, "You are not in this team.")
    am = db.query(Membership).filter_by(team_id=team.id, id=t.assignee_id).first()
    is_assignee = am and am.user_id == user.id
    if not is_assignee and actor.role not in ("leader","co_leader"):
        raise http(403, "Only the assignee or the leader can reopen this task.")
    t.status = "in_progress"
    db.commit()
    return {"ok": True, "status": t.status}


@router.post("/projects/{project_id}/team/demote")
def demote_leader(project_id: int, body: dict, db: Session = Depends(get_db), user=Depends(current_user)):
    from app.models import Team, Membership
    t = db.query(Team).filter_by(project_id=project_id).first()
    if not t:
        raise http(404, "Team not found.")
    me = db.query(Membership).filter_by(team_id=t.id, user_id=user.id, status="active").first()
    if not me or me.role != "leader":
        raise http(403, "Only a team leader can change a leader back to member.")
    uid = body.get("user_id")
    if not uid:
        raise http(400, "Please choose the member.")
    target = db.query(Membership).filter_by(team_id=t.id, id=int(uid), status="active").first()
    if not target:
        target = db.query(Membership).filter_by(team_id=t.id, user_id=int(uid), status="active").first()
    if not target:
        raise http(404, "Member not found.")
    if target.role != "leader":
        raise http(400, "This person is not a leader.")
    # prevent removing the last leader
    leaders = db.query(Membership).filter_by(team_id=t.id, role="leader", status="active").all()
    if len(leaders) <= 1:
        raise http(400, "There must be at least one leader in the team.")
    target.role = "member"
    db.commit()
    return {"ok": True, "message": "Leader changed to member."}


@router.post("/projects/{project_id}/rebalance/apply")
def apply_rebalance(project_id: int, db: Session = Depends(get_db), user=Depends(current_user)):
    from app.models import Project, Team, Membership, Task
    from app.services import run_engine
    p = db.get(Project, project_id)
    if not p:
        raise http(404, "Group not found.")
    t = db.query(Team).filter_by(project_id=project_id).first()
    me = db.query(Membership).filter_by(team_id=t.id, user_id=user.id, status="active").first()
    if not me or me.role not in ("leader", "co_leader"):
        raise http(403, "Only a team leader can apply a rebalance suggestion.")
    # find shares
    try:
        fair = run_engine(db, p) or {}
    except Exception:
        fair = {}
    shares = fair.get("shares", []) if isinstance(fair, dict) else []
    high = next((x for x in sorted(shares, key=lambda z: -Number(z.get("gap", 0)) if False else z.get("gap", 0)) if x.get("gap", 0) >= 10), None)
    low = next((x for x in sorted(shares, key=lambda z: z.get("gap", 0)) if x.get("gap", 0) <= -10), None)
    if not high or not low:
        raise http(400, "No rebalance is needed right now.")
    # pick the smallest planned task of high (not locked)
    tasks = db.query(Task).filter_by(project_id=project_id, assignee_id=high["member_id"], status="planned").order_by(Task.weight).all()
    if not tasks:
        raise http(400, "No planned task can be moved from " + high.get("name", "that member") + ".")
    task = tasks[0]
    task.assignee_id = low["member_id"]
    db.commit()
    return {"ok": True, "message": f"Move '{task.title}' from {high['name']} to {low['name']}."}


@router.patch("/work-logs/{wid}")
def edit_work_log(wid: int, b: WorkLogIn, u: User = Depends(current_user), db: Session = Depends(get_db)):
    from app.models import WorkLog, Task
    w = db.get(WorkLog, wid)
    if not w:
        raise http(404, "We couldn't find that work entry.")
    t = db.get(Task, w.task_id)
    p = sv.get_project(db, t.project_id)
    m = sv.access(db, u, p, write=True)
    if not m or m.id != w.membership_id:
        raise http(403, "Only the person who wrote this entry can edit it.")
    w.date = b.date
    w.description = b.description
    w.hours = b.hours
    w.evidence_type = b.evidence_type
    w.evidence_ref = (b.evidence_ref or "").strip() or None
    db.commit()
    return wl_out(db, w)


@router.delete("/work-logs/{wid}")
def delete_work_log(wid: int, u: User = Depends(current_user), db: Session = Depends(get_db)):
    from app.models import WorkLog, Task, EvidenceFile
    w = db.get(WorkLog, wid)
    if not w:
        raise http(404, "We couldn't find that work entry.")
    t = db.get(Task, w.task_id)
    p = sv.get_project(db, t.project_id)
    m = sv.access(db, u, p, write=True)
    if not m or m.id != w.membership_id:
        raise http(403, "Only the person who wrote this entry can delete it.")
    db.query(EvidenceFile).filter(EvidenceFile.work_log_id == wid).delete(synchronize_session=False)
    db.delete(w); db.commit()
    return {"ok": True, "message": "Work entry removed."}


@router.get("/projects/{project_id}/rebalance/watch")
def rebalance_watch(project_id: int, db: Session = Depends(get_db), user=Depends(current_user)):
    """If a planned task's assignee is more than 50 pts above another member, suggest swapping."""
    from app.models import Project, Team, Membership, Task
    from app.services import run_engine
    p = db.get(Project, project_id)
    if not p:
        raise http(404, "Group not found.")
    t = db.query(Team).filter_by(project_id=project_id).first()
    me = db.query(Membership).filter_by(team_id=t.id, user_id=user.id, status="active").first()
    if not me or me.role not in ("leader", "co_leader"):
        raise http(403, "Only a team leader can see this.")
    fair = run_engine(db, p) or {}
    shares = fair.get("shares", []) if isinstance(fair, dict) else []
    if not shares:
        return {"suggestions": []}
    high = max(shares, key=lambda x: x.get("actual_share", 0))
    low = min(shares, key=lambda x: x.get("actual_share", 0))
    if high["actual_share"] - low["actual_share"] < 50:
        return {"suggestions": []}
    planned = db.query(Task).filter_by(project_id=project_id, status="planned").all()
    out = []
    for task in planned:
        if task.assignee_id == high["member_id"]:
            out.append({"task_id": task.id, "title": task.title,
                        "from": high["name"], "to": low["name"],
                        "from_id": high["member_id"], "to_id": low["member_id"]})
    return {"suggestions": out}


@router.post("/projects/{project_id}/rebalance/swap")
def rebalance_swap(project_id: int, body: dict, db: Session = Depends(get_db), user=Depends(current_user)):
    from app.models import Team, Membership, Task
    t = db.query(Team).filter_by(project_id=project_id).first()
    me = db.query(Membership).filter_by(team_id=t.id, user_id=user.id, status="active").first()
    if not me or me.role not in ("leader", "co_leader"):
        raise http(403, "Only a team leader can swap an assignee.")
    task_id = body.get("task_id")
    to_id = body.get("to_id")
    task = db.get(Task, int(task_id)) if task_id else None
    if not task:
        raise http(404, "Task not found.")
    if task.status != "planned":
        raise http(400, "Only a planned task can be swapped.")
    task.assignee_id = int(to_id)
    try:
        from app.models import Membership as _M
        for m in db.query(_M).filter_by(team_id=t.id, status="active").all():
            _notify(db, m.user_id, "Task reassigned by the leader: " + task.title)
    except Exception:
        pass
    db.commit()
    return {"ok": True, "message": "Task reassigned."}


@router.get("/projects/{project_id}/report")
def team_report(project_id: int, db: Session = Depends(get_db), user=Depends(current_user)):
    from app.models import Team, Membership, Task, WorkLog, Project
    from app.services import run_engine
    t = db.query(Team).filter_by(project_id=project_id).first()
    if not t:
        raise http(404, "Team not found.")
    me = db.query(Membership).filter_by(team_id=t.id, user_id=user.id, status="active").first()
    if not me:
        raise http(403, "You are not in this team.")
    fair = run_engine(db, db.get(Project, project_id)) or {}
    shares = fair.get("shares", []) if isinstance(fair, dict) else []
    tasks = db.query(Task).filter_by(project_id=project_id).all()
    logs = db.query(WorkLog).filter(WorkLog.task_id.in_([x.id for x in tasks])).all() if tasks else []
    rows = [{"name": x.get("name"), "actual": x.get("actual_share"), "fair": x.get("fair_share"),
             "gap": x.get("gap"), "done": sum(1 for z in tasks if z.assignee_id == x.get("member_id") and z.status == "done")}
            for x in shares]
    return {"project_id": project_id, "tasks": len(tasks), "work_logs": len(logs),
            "held": fair.get("held", False), "rows": rows}


@router.get("/projects/{project_id}/score")
def contribution_score(project_id: int, db: Session = Depends(get_db), user=Depends(current_user)):
    from app.models import Team, Membership, Project
    from app.services import run_engine
    t = db.query(Team).filter_by(project_id=project_id).first()
    if not t:
        raise http(404, "Team not found.")
    me = db.query(Membership).filter_by(team_id=t.id, user_id=user.id, status="active").first()
    if not me:
        raise http(403, "You are not in this team.")
    fair = run_engine(db, db.get(Project, project_id)) or {}
    shares = fair.get("shares", []) if isinstance(fair, dict) else []
    out = [{"name": x.get("name"),
            "score": round(max(0, min(100, 50 + float(x.get("actual_share") or 0) - float(x.get("fair_share") or 0))), 1),
            "gap": round(float(x.get("gap") or 0), 1)} for x in shares]
    return {"scores": out}


@router.post("/projects/{project_id}/ratings/open")
def open_rating_round(project_id: int, db: Session = Depends(get_db), user=Depends(current_user)):
    from app.models import Team, Membership, RatingRound
    t = db.query(Team).filter_by(project_id=project_id).first()
    me = db.query(Membership).filter_by(team_id=t.id, user_id=user.id, status="active").first()
    if not me or me.role not in ("leader", "co_leader"):
        raise http(403, "Only a team leader can open a rating round.")
    r = RatingRound(project_id=project_id, opened_by=user.id, status="open")
    db.add(r); db.commit(); db.refresh(r)
    return {"id": r.id, "status": r.status}


@router.post("/projects/{project_id}/ratings/{round_id}/close")
def close_rating_round(project_id: int, round_id: int, db: Session = Depends(get_db), user=Depends(current_user)):
    from app.models import RatingRound
    r = db.get(RatingRound, round_id)
    if not r:
        raise http(404, "Rating round not found.")
    r.status = "closed"; db.commit()
    return {"ok": True}


@router.post("/projects/{project_id}/ratings/{round_id}/rate")
def rate_peer(project_id: int, round_id: int, body: dict, db: Session = Depends(get_db), user=Depends(current_user)):
    from app.models import PeerRating
    ratee = body.get("ratee_id"); score = body.get("score")
    if ratee is None or score is None:
        raise http(400, "Please choose a teammate and a score.")
    db.add(PeerRating(project_id=project_id, rater_id=user.id, ratee_id=int(ratee), score=int(score)))
    db.commit()
    return {"ok": True, "message": "Rating sent."}


@router.get("/projects/{project_id}/ratings/outliers")
def rating_outliers(project_id: int, db: Session = Depends(get_db), user=Depends(current_user)):
    from app.models import PeerRating
    rows = db.query(PeerRating).filter_by(project_id=project_id).all()
    by = {}
    for r in rows:
        by.setdefault(r.ratee_id, []).append(r.score)
    out = []
    for uid, scores in by.items():
        if len(scores) >= 2:
            avg = sum(scores) / len(scores)
            if avg <= 2 or avg >= 9:
                out.append({"user_id": uid, "average": round(avg, 1), "count": len(scores)})
    return {"outliers": out}


@router.get("/projects/{project_id}/ratings/open-round")
def latest_open_round(project_id: int, db: Session = Depends(get_db), user=Depends(current_user)):
    from app.models import RatingRound, Team, Membership
    t = db.query(Team).filter_by(project_id=project_id).first()
    me = db.query(Membership).filter_by(team_id=t.id, user_id=user.id, status="active").first()
    if not me:
        raise http(403, "You are not in this team.")
    r = db.query(RatingRound).filter_by(project_id=project_id, status="open").order_by(RatingRound.id.desc()).first()
    return {"id": r.id if r else None}


@router.get("/projects/{project_id}/ratings/mine")
def my_ratings(project_id: int, db: Session = Depends(get_db), user=Depends(current_user)):
    from app.models import PeerRating, User
    rows = db.query(PeerRating).filter_by(project_id=project_id, rater_id=user.id).order_by(PeerRating.id.desc()).all()
    out = []
    for r in rows:
        u = db.get(User, r.ratee_id)
        out.append({"ratee_id": r.ratee_id, "ratee_name": u.name if u else str(r.ratee_id), "score": r.score})
    return out
