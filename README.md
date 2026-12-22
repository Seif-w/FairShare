# FairShare backend (pilot)

One FastAPI app, one Postgres database, versioned API at `/api/v1`. The website and the Android app use the same API.
The contract is `backend/openapi.json` (also live at `/api/v1/openapi.json`). Design: `docs/DESIGN.md`.

## Run locally
```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
createdb fairshare                       # needs PostgreSQL 14+
cp .env.example .env                     # then edit the values
python -m app.initdb                     # creates tables
uvicorn app.main:app --reload            # http://localhost:8000/docs
```
Tests need a Postgres with user `fs` / password `fs` and a database `fairshare_test` (the tests wipe it):
`python -m pytest -q`

## API base URL for the clients
- Web: set `VITE_API_BASE` (e.g. `http://localhost:8000/api/v1`).
- Android emulator: `http://10.0.2.2:8000/api/v1` (10.0.2.2 is the emulator's name for your computer). A real phone uses your computer's LAN address. Set it once in `BuildConfig`.

## What is enforced where
Everything below is enforced **in the API code** (clients only display). Nothing is UI-only.
| Rule | Where |
|---|---|
| Roles, project visibility (team + supervisor only) | `services.access`, 404 for outsiders |
| Leader/member limits, one leader, a student leads one team | API checks + partial unique indexes |
| Weights add up to at most 100; reviewer is never the assignee | API + `CHECK assignee <> reviewer` |
| More than half confirm before Planned; weight/assignee lock after start | `confirm_task`, `edit_task`, change requests |
| At least one evidence before submit; only the reviewer reviews | `submit_task`, `review_task` |
| File type, size, content check; stored under random names | `upload_evidence` |
| Fair share, gap, alerts, hold, rebalance | `app/engine.py` (pure) + `services.run_engine` |
| One open alert per member | partial unique index `uq_one_open_alert` |

## Indexes added
users(email) unique · memberships(team_id,user_id) unique · one leader per team and one led team per student (partial unique) · tasks(assignee_id) · tasks(project_id,status) · alerts(membership_id,status) and one-open-alert (partial unique) · notifications(user_id,read) · plus foreign-key lookups on change_log, work_logs, reviews, evidence_files, rebalance_suggestions, capacity_history.

## Operations wrapped in a transaction
Every request is one transaction (commit on success, rollback on any error). Shares-affecting writes (task create, edit, confirm, start, submit, review, change requests, rebalance accept/reject, capacity change, adding a member) lock the project row first, then re-read the task. Alerts and suggestions are updated in the same transaction as the change that caused them.
Concurrent-update tests (`tests/test_concurrency.py`): two creates vs the 100-point cap; two edits of one weight; two assignee changes; a triple-click on Accept; simultaneous confirmations. Removing the lock makes these fail.

## Deploy, rollback, failure notes
- Staging first, same image and settings shape as production.
- Start the new container beside the old one; switch traffic only after `/health` is OK; keep the old image.
- **Rollback** = point traffic back at the old image. Schema changes must be additive (add columns/tables first, remove later) so the old image still works.
- **Config typos:** settings are validated at startup. A bad value or an unknown `FAIRSHARE_*` name in `.env` stops the new container from booting, so the old one keeps serving.
- Every response carries `X-Request-Id`; requests and crashes are logged with it.
- Backups: nightly encrypted `pg_dump`, tested restore. Data is kept forever (decided), so backups matter.

## Not built yet
Scores, rating rounds and peer ratings (TC11, TC12), reports, Alembic migrations (tables are created with `initdb`), the website, the Android app.
