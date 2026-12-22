# FairShare: design doc (pilot, scaling level 1)

## 1. Diagram
```
user -> client (Web SPA | Android app) -> HTTPS -> /api/v1 (one FastAPI monolith) -> PostgreSQL
                                                     |-> evidence files on server disk (volume)
user <- client <- JSON <- backend <- rows
```
Extra pieces: none. No cache, queue, search or load balancer. One team of 4-7 people
produces a handful of requests a minute. Revisit only when traffic or latency says so.
Notifications are in-app rows (polled), so no queue or email service is needed.

## 2. Stack and why
| Part | Choice | Why |
|---|---|---|
| Backend | Python, FastAPI, SQLAlchemy 2, Alembic | OpenAPI is generated from the code, so the contract is defined once |
| DB | PostgreSQL | Relational data, many joins, transactions, row locks |
| Web | React + Vite + TypeScript, types generated from OpenAPI | Reuses the motion kit |
| Android | Native Kotlin + Jetpack Compose | You have Android Studio; Keystore, CameraX, notifications are first-class; app is a thin client. Cost: no iOS (not required) |
| Evidence | Backend upload endpoint, files on a mounted volume, metadata in Postgres | Simplest for one team. Cost: not horizontally scalable; move to object storage at level 2 |

## 3. Three-goal tradeoff
- Reliability: one server + one DB has few failure modes; Postgres WAL protects writes. Hurts: single point of failure (acceptable for a pilot, nightly backups).
- Scalability: deliberately low. Pilot first; the engine is pure and the API stateless, so adding replicas later is easy.
- Maintainability: highest priority. Monolith, one contract, one pure engine, tests per rule.

## 4. Database: SQL, by counting joins
users, teams, memberships, projects, tasks, confirmations, work logs, reviews, alerts, ratings, reports all join to each other. Postgres (B-tree, WAL) fits read-heavy reports with transactional writes. No Elasticsearch, InfluxDB or ClickHouse.

## 5. Failure plan
- Staging identical to production; deploy to staging first.
- Gradual rollout: new container beside the old one, switch traffic, keep the old image.
- Fast rollback: redeploy previous image. Migrations are expand-then-contract (additive), so the previous image still works against the new schema. `alembic downgrade` only for data-safe steps.
- Config typos: settings validated at startup (pydantic); the app refuses to boot on bad config, so it never serves traffic misconfigured. Risk: a bad deploy stays down, so the old container keeps serving until the new one passes `/health`.
- Logging: structured request logs with request id; errors and engine runs logged. Monitoring: `/health`, uptime ping, DB disk and backup age alerts.
- Race conditions: see section 7.

## 6. Schema outline
users(id, name, email unique, password_hash, kind) · projects(id, supervisor_id, title, description, start, deadline, status, min_task_count) · teams(id, project_id unique, name) · memberships(id, user, team, role, joined_at, capacity) · capacity_history(membership, capacity, changed_at) · tasks(id, project, title, description, type, weight, due, status, assignee, reviewer, version) · task_confirmations(task, user, kind, at) · change_log(id, task, by, field, old, new, reason, at) · work_logs(id, task, date, description, hours, evidence_type, evidence_ref) · evidence_files(id, work_log, path, size, mime) · reviews(id, task, reviewer, decision, comment, at) · alerts(id, member, level, gap, at, status) · rebalance_suggestions(id, task, from, to, status) · scores(member, project, completed, timeliness, review_quality, participation, peer, total, at) · rating_rounds(id, project, opens, closes) · peer_ratings(id, round, rater, rated, value 1-5) · reports(id, project, generated_at) · notifications(id, user, message, at, read).

Indexes (only what we search by): users(email) unique; memberships(team_id, user_id) unique; tasks(assignee_id), tasks(project_id, status); alerts(member_id, status); peer_ratings(round_id, rated_id); notifications(user_id, read).

## 7. Transaction boundaries (each has a concurrent-update test)
Task create / assign / weight change / status change; confirmation counting; review decision (+ score recompute); engine run (+ alert open/resolve); rebalance accept (reassign + log + recalc); rating submit; rating-round close. Method: `SELECT ... FOR UPDATE` on the task (or project row for weight sums), plus a `version` column for optimistic checks. Two writes to one task: one wins, the other gets 409 and reloads.

## 8. API contract
Single versioned REST/JSON at `/api/v1`, additive-only changes, OpenAPI at `/openapi.json`. Web generates TS types; Android generates a Kotlin client from the same file. Clients never compute shares, gaps, alerts or scores. The API enforces: roles, evidence-before-submit, weight lock, reviewer != assignee, rating privacy, alert hold. Auth: short-lived access token + refresh, same on both clients; Android stores tokens with Keystore-backed EncryptedSharedPreferences.

## 9. Retention and privacy (decided)
Project data is kept forever: no automatic deletion job. Closed projects are read-only. Visibility stays as in the spec: only the project's team and its supervisor can read it. Anonymous peer ratings are visible to the supervisor only. Because data lives forever, backups are encrypted and the DB is never exposed publicly. If deletion on request is needed later, it is a separate, explicit admin action.

## 10. Design calls made (change any of these)
- Team size: 3 to 6 people **including** the leader (your brief says "one leader plus 3-6 members in total"; the assumptions page says 3-6 people). Tasks cannot be planned until the team has 3.
- Task becomes Planned when **more than half** of all team members (leader included) confirm. The leader proposing does not count as a confirmation.
- Only confirmed tasks (Planned and later) count in shares and alerts. Proposed tasks do not (TC10).
- Before work starts, the leader may edit weight/assignee directly; it is logged and the team must confirm again (back to Proposed). After work starts, it needs a change request confirmed by more than half (TC9).
- Rebalance picks, from the giver's still-Planned tasks, the one that leaves the worst gap smallest (ties: lowest id). Locked work is never suggested. A rejected suggestion is not repeated.
- Every write to a project takes a row lock on that project first. This serialises writes per project (fine for a pilot: one team = a few writes a minute) and removes whole classes of races. Cost: a hot project cannot write in parallel.
- Supervisor accounts can require an invite code (`FAIRSHARE_SUPERVISOR_INVITE_CODE`), so students cannot self-register as supervisors.
