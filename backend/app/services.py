"""Business rules shared by routes. The API owns every rule; clients only display."""
from __future__ import annotations
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session
from . import engine as eng
from .models import (Alert, Membership, Notification, Project, RebalanceSuggestion, Task, User, now)

LIVE = ("planned", "in_progress", "in_review", "done")  # statuses the engine counts
MAX_TEAM = 6
MIN_TEAM = 2


def http(code: int, msg: str) -> HTTPException:
    return HTTPException(code, msg)


def get_project(db: Session, pid: int, lock: bool = False) -> Project:
    q = select(Project).where(Project.id == pid)
    if lock:  # serialises every shares-affecting write of one project (pilot-scale, simple, race-free)
        q = q.with_for_update()
    p = db.scalar(q.execution_options(populate_existing=True))
    if not p:
        raise http(404, "We couldn't find that project, or you don't have access to it.")
    return p


def access(db: Session, user: User, project: Project, write: bool = False) -> Optional[Membership]:
    """Team members and the project's supervisor only. Everyone else gets 404 (no leaking)."""
    m = None
    if user.kind == "supervisor":
        if project.supervisor_id != user.id:
            raise http(404, "We couldn't find that project, or you don't have access to it.")
    else:
        m = db.scalar(select(Membership).where(Membership.team_id == project.team.id, Membership.user_id == user.id))
        if not m:
            raise http(404, "We couldn't find that project, or you don't have access to it.")
    if write and project.status != "active":
        raise http(409, "This project is closed, so it can only be viewed.")
    return m


def require_leader(m: Optional[Membership]) -> Membership:
    if not m or m.role != "leader":
        raise http(403, "Only the team leader can do this.")
    return m


def locked_task(db: Session, tid: int) -> tuple[Task, Project]:
    t0 = db.get(Task, tid)
    if not t0:
        raise http(404, "We couldn't find that task.")
    p = get_project(db, t0.project_id, lock=True)
    db.refresh(t0)  # re-read after the lock: sees whatever the winner of a race committed
    return t0, p


def notify(db: Session, user_id: int, message: str) -> None:
    db.add(Notification(user_id=user_id, message=message))


def resolve_people(team, assignee_id, reviewer_id):
    """Assignee is required; reviewer is optional. If reviewer is missing, keep None."""
    ids = {m.id: m for m in team.members}
    if assignee_id is None:
        raise http(422, "Please choose someone from this team as the assignee.")
    if assignee_id not in ids:
        raise http(422, "Please choose someone from this team as the assignee.")
    if reviewer_id is not None and reviewer_id not in ids:
        raise http(422, "Please choose someone from this team as the reviewer.")
    if reviewer_id is not None and reviewer_id == assignee_id:
        raise http(422, "Nobody can review their own work. Please choose a different reviewer.")
    return reviewer_id


def weight_total(db: Session, project_id: int, exclude: Optional[int] = None) -> Decimal:
    q = select(Task.weight).where(Task.project_id == project_id)
    if exclude:
        q = q.where(Task.id != exclude)
    return sum(db.scalars(q).all(), Decimal(0))


def dec(f) -> Decimal:
    return (Decimal(f.numerator) / Decimal(f.denominator)).quantize(Decimal("0.01"), ROUND_HALF_UP)


def compute(db: Session, project: Project):
    ms = project.team.members
    if not ms:
        return None
    tasks = db.scalars(select(Task).where(Task.project_id == project.id, Task.status.in_(LIVE))).all()
    return eng.compute([eng.Member(str(m.id), m.capacity) for m in ms],
                       [eng.Task(str(t.id), t.weight, str(t.assignee_id), t.status) for t in tasks],
                       project.min_task_count)


def run_engine(db: Session, project: Project):
    """Runs on every task create/assign/reassign/change/complete, inside the caller's transaction."""
    res = compute(db, project)
    if res is None or res.held:
        _sync_suggestion(db, project, None)
        return res
    ms = {m.id: m for m in project.team.members}
    leader = next((m for m in ms.values() if m.role == "leader"), None)
    for s in res.shares:
        mid = int(s.member_id)
        open_ = db.scalar(select(Alert).where(Alert.membership_id == mid, Alert.status == "open"))
        if s.level in ("warning", "critical"):
            gap = dec(s.gap)
            if open_:
                open_.level, open_.gap = s.level, gap
            else:
                db.add(Alert(membership_id=mid, level=s.level, gap=gap))
                msg = (f"{s.level.capitalize()} alert: {ms[mid].user.name} is {abs(gap)} points "
                       f"{'above' if gap > 0 else 'below'} their fair share")
                for uid in {ms[mid].user_id, leader.user_id if leader else None} - {None}:
                    notify(db, uid, msg)
        elif open_:
            open_.status, open_.resolved_at = "resolved", now()
    _sync_suggestion(db, project, res)
    return res


def _sync_suggestion(db: Session, project: Project, res) -> None:
    s = res.suggestion if res is not None and not res.held else None
    pend = db.scalars(select(RebalanceSuggestion).join(Task, Task.id == RebalanceSuggestion.task_id)
                      .where(Task.project_id == project.id, RebalanceSuggestion.status == "pending")).all()
    keep = None
    for r in pend:
        if s and (r.task_id, r.from_member, r.to_member) == (int(s.task_id), int(s.from_member), int(s.to_member)):
            keep = r
        else:
            r.status = "superseded"
    if s and not keep:
        key = (int(s.task_id), int(s.from_member), int(s.to_member))
        was_rejected = db.scalar(select(RebalanceSuggestion.id).where(
            RebalanceSuggestion.task_id == key[0], RebalanceSuggestion.from_member == key[1],
            RebalanceSuggestion.to_member == key[2], RebalanceSuggestion.status == "rejected").limit(1))
        if not was_rejected:
            db.add(RebalanceSuggestion(task_id=key[0], from_member=key[1], to_member=key[2]))
            leader = next((m for m in project.team.members if m.role == "leader"), None)
            if leader:
                notify(db, leader.user_id, "Rebalance suggestion: a task could move to even out the work")


def set_leader(db, project_id, actor_id, target_user_id):
    """Promote target to leader; old leader becomes member. Only current leader may do this."""
    lock_project(db, project_id)
    actor = active_member(db, project_id, actor_id)
    if actor.role != 'leader':
        raise Forbidden("Only the team leader can change the leader.")
    target = active_member(db, project_id, target_user_id)
    if target.role == 'leader':
        return target
    old = db.query(Membership).filter_by(project_id=project_id, role='leader').first()
    if old:
        old.role = 'member'
    target.role = 'leader'
    db.add(ChangeLog(project_id=project_id, actor_id=actor_id, entity='membership',
                     entity_id=target.id, field='role', old_value='member', new_value='leader'))
    db.commit()
    return target


def remove_member(db, project_id, actor_id, target_user_id):
    lock_project(db, project_id)
    actor = active_member(db, project_id, actor_id)
    if actor.role != 'leader':
        raise Forbidden("Only the team leader can remove a member.")
    if actor_id == target_user_id:
        raise BadRequest("You cannot remove yourself. Promote another leader first.")
    target = active_member(db, project_id, target_user_id)
    if target.role == 'leader':
        raise BadRequest("You cannot remove another leader. Change their role first.")
    target.status = 'removed'
    db.add(ChangeLog(project_id=project_id, actor_id=actor_id, entity='membership',
                     entity_id=target.id, field='status', old_value='active', new_value='removed'))
    db.commit()
    return target


def leave_team(db, project_id, user_id):
    lock_project(db, project_id)
    me = active_member(db, project_id, user_id)
    if me.role == 'leader':
        others = db.query(Membership).filter_by(project_id=project_id, role='leader', status='active').all()
        if len(others) <= 1:
            raise BadRequest("You are the only leader. Promote someone else first.")
    me.status = 'left'
    db.add(ChangeLog(project_id=project_id, actor_id=user_id, entity='membership',
                     entity_id=me.id, field='status', old_value='active', new_value='left'))
    db.commit()
    return me


def team_members(db, project_id, actor_id):
    active_member(db, project_id, actor_id)
    return db.query(Membership).filter(
        Membership.project_id == project_id,
        Membership.status == 'active'
    ).order_by(Membership.id).all()


def team_of_project(db, project_id):
    from app.models import Team
    t = db.query(Team).filter_by(project_id=project_id).first()
    if not t:
        raise NotFound("This project does not have a team yet.")
    return t


def active_member_by_team(db, team_id, user_id):
    from app.models import Membership
    m = db.query(Membership).filter_by(team_id=team_id, user_id=user_id, status='active').first()
    if not m:
        raise Forbidden("You are not an active member of this team.")
    return m


def team_members(db, project_id, actor_id):
    from app.models import Membership
    t = team_of_project(db, project_id)
    active_member_by_team(db, t.id, actor_id)
    return db.query(Membership).filter_by(team_id=t.id, status='active').order_by(Membership.id).all()


def set_leader(db, project_id, actor_id, target_user_id):
    from app.models import Membership, ChangeLog
    lock_project(db, project_id)
    t = team_of_project(db, project_id)
    actor = active_member_by_team(db, t.id, actor_id)
    if actor.role != 'leader':
        raise Forbidden("Only the team leader can change the leader.")
    target = active_member_by_team(db, t.id, target_user_id)
    if target.role == 'leader':
        return target
    old = db.query(Membership).filter_by(team_id=t.id, role='leader', status='active').first()
    if old:
        old.role = 'member'
    target.role = 'leader'
    db.add(ChangeLog(project_id=project_id, actor_id=actor_id, entity='membership',
                     entity_id=target.id, field='role', old_value='member', new_value='leader'))
    db.commit()
    return target


def remove_member(db, project_id, actor_id, target_user_id):
    from app.models import Membership, ChangeLog
    lock_project(db, project_id)
    t = team_of_project(db, project_id)
    actor = active_member_by_team(db, t.id, actor_id)
    if actor.role != 'leader':
        raise Forbidden("Only the team leader can remove a member.")
    if actor_id == target_user_id:
        raise BadRequest("You cannot remove yourself. Promote another leader first.")
    target = active_member_by_team(db, t.id, target_user_id)
    if target.role == 'leader':
        raise BadRequest("You cannot remove another leader. Change their role first.")
    target.status = 'removed'
    db.add(ChangeLog(project_id=project_id, actor_id=actor_id, entity='membership',
                     entity_id=target.id, field='status', old_value='active', new_value='removed'))
    db.commit()
    return target


def leave_team(db, project_id, user_id):
    from app.models import Membership, ChangeLog
    lock_project(db, project_id)
    t = team_of_project(db, project_id)
    me = active_member_by_team(db, t.id, user_id)
    if me.role == 'leader':
        leaders = db.query(Membership).filter_by(team_id=t.id, role='leader', status='active').all()
        if len(leaders) <= 1:
            raise BadRequest("You are the only leader. Promote someone else first.")
    me.status = 'left'
    db.add(ChangeLog(project_id=project_id, actor_id=user_id, entity='membership',
                     entity_id=me.id, field='status', old_value='active', new_value='left'))
    db.commit()
    return me


def invite_member(db, project_id, actor_id, email):
    from app.models import Membership, User, Notification
    lock_project(db, project_id)
    t = team_of_project(db, project_id)
    actor = active_member_by_team(db, t.id, actor_id)
    if actor.role != 'leader':
        raise Forbidden("Only the team leader can invite members.")
    target = db.query(User).filter(User.email == email).first()
    if not target:
        raise BadRequest("That email is not registered yet. Ask your teammate to sign up first.")
    if target.id == actor_id:
        raise BadRequest("You are already in the team.")
    existing = db.query(Membership).filter_by(team_id=t.id, user_id=target.id).first()
    if existing and existing.status in ('active', 'invited'):
        raise BadRequest("This person is already in the team or already invited.")
    active = db.query(Membership).filter_by(team_id=t.id, status='active').count()
    pending = db.query(Membership).filter_by(team_id=t.id, status='invited').count()
    if active + pending >= 6:
        raise BadRequest("A team can have at most 6 people. Remove someone or wait for a decline.")
    if existing:
        existing.status = 'invited'
        existing.role = 'member'
    else:
        db.add(Membership(team_id=t.id, user_id=target.id, role='member', status='invited', capacity=10))
    db.add(Notification(user_id=target.id, message=f"You are invited to join project {project_id} as a member."))
    db.commit()
    return {"ok": True, "message": "Invitation sent."}


def accept_invite(db, project_id, user_id):
    from app.models import Membership, Notification
    t = team_of_project(db, project_id)
    m = db.query(Membership).filter_by(team_id=t.id, user_id=user_id, status='invited').first()
    if not m:
        raise BadRequest("You do not have a pending invitation for this project.")
    m.status = 'active'
    db.add(Notification(user_id=user_id, message=f"You joined project {project_id}."))
    db.commit()
    return m


def decline_invite(db, project_id, user_id):
    from app.models import Membership
    t = team_of_project(db, project_id)
    m = db.query(Membership).filter_by(team_id=t.id, user_id=user_id, status='invited').first()
    if not m:
        raise BadRequest("You do not have a pending invitation for this project.")
    m.status = 'removed'
    db.commit()
    return m


def create_project_with_leader(db, supervisor_id, title, leader_email, start_date, deadline, min_task_count):
    from app.models import Project, Team, Membership, User, Notification
    leader = db.query(User).filter(User.email == leader_email).first()
    if not leader:
        raise BadRequest("The leader email is not registered. Ask the leader to sign up first.")
    if leader.kind != 'student':
        raise BadRequest("The leader must be a student account.")
    p = Project(title=title, supervisor_id=supervisor_id, start_date=start_date,
                deadline=deadline, min_task_count=min_task_count, status='forming')
    db.add(p); db.flush()
    t = Team(project_id=p.id, name=title)
    db.add(t); db.flush()
    db.add(Membership(team_id=t.id, user_id=leader.id, role='leader', status='invited', capacity=10))
    db.add(Notification(user_id=leader.id, message=f"You are invited to lead project '{title}'. Open the project to accept."))
    db.commit()
    return p
