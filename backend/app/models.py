from __future__ import annotations
import datetime as dt
from decimal import Decimal
from typing import Optional
from sqlalchemy import (CheckConstraint, Date, DateTime, ForeignKey, Index, Integer, Numeric, String, Text,
                        UniqueConstraint, text)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


class Base(DeclarativeBase):
    pass


TS = DateTime(timezone=True)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(254), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    kind: Mapped[str] = mapped_column(String(12))  # supervisor | student
    __table_args__ = (CheckConstraint("kind in ('supervisor','student')"),)


class Project(Base):
    __tablename__ = "projects"
    id: Mapped[int] = mapped_column(primary_key=True)
    supervisor_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    start_date: Mapped[dt.date] = mapped_column(Date)
    deadline: Mapped[dt.date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(10), default="active")  # active | closed
    min_task_count: Mapped[int] = mapped_column(Integer, default=6)
    team: Mapped["Team"] = relationship(back_populates="project", uselist=False)
    __table_args__ = (CheckConstraint("status in ('active','closed')"), CheckConstraint("min_task_count >= 1"))


class Team(Base):
    join_code: Mapped[str] = mapped_column(String(8), unique=True, nullable=True)
    __tablename__ = "teams"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    project: Mapped[Project] = relationship(back_populates="team")
    members: Mapped[list["Membership"]] = relationship(order_by="Membership.id")


class Membership(Base):
    __tablename__ = "memberships"
    status: Mapped[str] = mapped_column(String(16), default="active")
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"))
    role: Mapped[str] = mapped_column(String(8))  # leader | member
    joined_at: Mapped[dt.datetime] = mapped_column(TS, default=now)
    capacity: Mapped[Decimal] = mapped_column(Numeric(6, 2))  # hours per week
    user: Mapped[User] = relationship()
    __table_args__ = (
        UniqueConstraint("team_id", "user_id"),
        CheckConstraint("capacity > 0"), CheckConstraint("role in ('leader','member')"),
        Index("uq_one_leader_per_team", "team_id", unique=True, postgresql_where=text("role = 'leader'")),
        Index("uq_user_leads_one_team", "user_id", unique=True, postgresql_where=text("role = 'leader'")),
    )


class CapacityHistory(Base):
    __tablename__ = "capacity_history"
    id: Mapped[int] = mapped_column(primary_key=True)
    membership_id: Mapped[int] = mapped_column(ForeignKey("memberships.id"), index=True)
    capacity: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    changed_at: Mapped[dt.datetime] = mapped_column(TS, default=now)


class Task(Base):
    __tablename__ = "tasks"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    type: Mapped[str] = mapped_column(String(8), default="task")  # task | other
    weight: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    due_date: Mapped[Optional[dt.date]] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(12), default="proposed")  # proposed|planned|in_progress|in_review|done
    assignee_id: Mapped[int] = mapped_column(ForeignKey("memberships.id"), index=True)
    reviewer_id: Mapped[Optional[int]] = mapped_column(ForeignKey("memberships.id"), nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[dt.datetime] = mapped_column(TS, default=now)
    started_at: Mapped[Optional[dt.datetime]] = mapped_column(TS)
    submitted_at: Mapped[Optional[dt.datetime]] = mapped_column(TS)
    completed_at: Mapped[Optional[dt.datetime]] = mapped_column(TS)
    __table_args__ = (
        CheckConstraint("weight > 0 and weight <= 100"), CheckConstraint("assignee_id <> reviewer_id"),
        CheckConstraint("status in ('proposed','planned','in_progress','in_review','done')"),
        CheckConstraint("type in ('task','other')"),
        Index("ix_tasks_project_status", "project_id", "status"),
    )


class TaskConfirmation(Base):
    __tablename__ = "task_confirmations"
    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"))
    membership_id: Mapped[int] = mapped_column(ForeignKey("memberships.id"))
    at: Mapped[dt.datetime] = mapped_column(TS, default=now)
    __table_args__ = (UniqueConstraint("task_id", "membership_id"),)


class ChangeLog(Base):
    __tablename__ = "change_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), index=True)
    changed_by: Mapped[int] = mapped_column(ForeignKey("memberships.id"))
    field: Mapped[str] = mapped_column(String(40))
    old_value: Mapped[str] = mapped_column(Text)
    new_value: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
    at: Mapped[dt.datetime] = mapped_column(TS, default=now)


class ChangeRequest(Base):
    __tablename__ = "change_requests"
    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), index=True)
    field: Mapped[str] = mapped_column(String(20))  # weight | assignee_id
    new_value: Mapped[str] = mapped_column(String(40))
    reason: Mapped[str] = mapped_column(Text)
    requested_by: Mapped[int] = mapped_column(ForeignKey("memberships.id"))
    status: Mapped[str] = mapped_column(String(10), default="pending")  # pending | applied
    created_at: Mapped[dt.datetime] = mapped_column(TS, default=now)


class ChangeRequestConfirmation(Base):
    __tablename__ = "change_request_confirmations"
    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("change_requests.id"))
    membership_id: Mapped[int] = mapped_column(ForeignKey("memberships.id"))
    __table_args__ = (UniqueConstraint("request_id", "membership_id"),)


class WorkLog(Base):
    __tablename__ = "work_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), index=True)
    membership_id: Mapped[int] = mapped_column(ForeignKey("memberships.id"))
    date: Mapped[dt.date] = mapped_column(Date)
    description: Mapped[str] = mapped_column(Text)
    hours: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    evidence_type: Mapped[Optional[str]] = mapped_column(String(6))  # file | link | note
    evidence_ref: Mapped[Optional[str]] = mapped_column(Text)
    __table_args__ = (CheckConstraint("hours > 0 and hours <= 24"),)


class EvidenceFile(Base):
    __tablename__ = "evidence_files"
    id: Mapped[int] = mapped_column(primary_key=True)
    work_log_id: Mapped[int] = mapped_column(ForeignKey("work_logs.id"), index=True)
    path: Mapped[str] = mapped_column(Text)
    original_name: Mapped[str] = mapped_column(String(255))
    mime: Mapped[str] = mapped_column(String(100))
    size: Mapped[int] = mapped_column(Integer)


class Review(Base):
    __tablename__ = "reviews"
    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), index=True)
    reviewer_id: Mapped[Optional[int]] = mapped_column(ForeignKey("memberships.id"), nullable=True)
    decision: Mapped[str] = mapped_column(String(10))  # approved | rejected
    comment: Mapped[str] = mapped_column(Text, default="")
    at: Mapped[dt.datetime] = mapped_column(TS, default=now)


class Alert(Base):
    __tablename__ = "alerts"
    id: Mapped[int] = mapped_column(primary_key=True)
    membership_id: Mapped[int] = mapped_column(ForeignKey("memberships.id"))
    level: Mapped[str] = mapped_column(String(8))  # warning | critical
    gap: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    created_at: Mapped[dt.datetime] = mapped_column(TS, default=now)
    status: Mapped[str] = mapped_column(String(8), default="open")  # open | resolved
    resolved_at: Mapped[Optional[dt.datetime]] = mapped_column(TS)
    __table_args__ = (
        Index("ix_alerts_member_status", "membership_id", "status"),
        # DB guard: at most one open alert per member, even under races
        Index("uq_one_open_alert", "membership_id", unique=True, postgresql_where=text("status = 'open'")),
    )


class RebalanceSuggestion(Base):
    __tablename__ = "rebalance_suggestions"
    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), index=True)
    from_member: Mapped[int] = mapped_column(ForeignKey("memberships.id"))
    to_member: Mapped[int] = mapped_column(ForeignKey("memberships.id"))
    status: Mapped[str] = mapped_column(String(10), default="pending")  # pending|accepted|rejected|superseded
    created_at: Mapped[dt.datetime] = mapped_column(TS, default=now)


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[dt.datetime] = mapped_column(TS, default=now)
    read: Mapped[bool] = mapped_column(default=False)
    __table_args__ = (Index("ix_notifications_user_read", "user_id", "read"),)


class PeerRating(Base):
    __tablename__ = "peer_ratings"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    rater_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    ratee_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    score: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[dt.datetime] = mapped_column(TS, default=now)


class RatingRound(Base):
    __tablename__ = "rating_rounds"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    opened_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(String(16), default="open")
    created_at: Mapped[dt.datetime] = mapped_column(TS, default=now)
