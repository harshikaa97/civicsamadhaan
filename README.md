# CivicSamadhaan

AI-powered civic grievance management platform — backend.

FastAPI · SQLAlchemy 2.0 (async) · PostgreSQL · Alembic · Pydantic Settings

This repository currently contains the **backend foundation, user
authentication and the grievance workflow endpoints**: configuration, database
layer, migrations, health endpoints, registration, JWT login, the token/role
guards, filing a complaint, listing your own complaints, changing a complaint's
status as staff, the status history, assignment to a department and an officer,
and the officer queue. The AI triage pipeline, notifications and the frontend
are not built yet.

New to the project? Read [HANDOFF.md](HANDOFF.md) first: it covers
requirements, architecture, what works, what does not, and the roadmap.

## Layout

```
app/
├── main.py          FastAPI app factory + lifespan
├── core/            config, logging, error handling, password/JWT primitives
├── db/              declarative base, engine, session dependency
├── api/             shared dependencies (auth guard) and versioned routers
├── modules/         feature modules; each owns router/service/repository/models
└── scripts/         one-off commands that run outside the API (create_user)
alembic/             migrations (async, URL read from Settings)
tests/               pytest suite; real Postgres, transaction rollback per test
```

Layering rule: `router -> service -> repository -> model`. Each layer talks only
to the one below it.

## Quick start (Docker)

```bash
cp .env.example .env          # then edit POSTGRES_PASSWORD if you like
docker compose up --build
```

- API docs: <http://localhost:8000/docs>
- Liveness: <http://localhost:8000/api/v1/health/live>
- Readiness: <http://localhost:8000/api/v1/health/ready>

Create the schema:

```bash
docker compose run --rm api alembic upgrade head
```

The API service waits for the database's `pg_isready` healthcheck before
starting, so the first boot is not a race.

## Local development (without Docker for the API)

Postgres still comes from compose; Python runs on your machine.

```bash
cp .env.example .env
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

docker compose up -d db
alembic upgrade head
uvicorn app.main:app --reload
```

`.env` is read from the working directory, so run these commands from the
project root.

## Tests

```bash
pytest
```

By default the suite starts a throwaway `postgres:16-alpine` container
(testcontainers) and applies migrations once. To use a database you already have
— CI service containers, or a machine without Docker — set:

```bash
TEST_DATABASE_URL=postgresql+asyncpg://user:pass@localhost:5432/civic_test pytest
```

Use a dedicated database: tests roll back their own writes, but they do not
truncate anything that was already there.

## Authentication

| Endpoint | Method | Who | Purpose |
| --- | --- | --- | --- |
| `/api/v1/auth/register` | POST | anyone | create a citizen account (JSON body) |
| `/api/v1/auth/login` | POST | anyone | exchange email and password for a token |
| `/api/v1/auth/me` | GET | signed-in user | return the account behind the token |

Login uses the OAuth2 password form (`application/x-www-form-urlencoded`, with
**`username` = your email** and `password`), not JSON. That is what makes the
Authorize button in `/docs` work: log in there once and every protected endpoint
receives the token.

Tokens are HS256 JWTs that last 30 minutes (`ACCESS_TOKEN_EXPIRE_MINUTES`). There
is no refresh token yet, so a client logs in again after expiry. Send one as
`Authorization: Bearer <token>`.

Failures, so a client can tell them apart:

| Status | Code | Meaning |
| --- | --- | --- |
| 401 | `invalid_credentials` | login only: wrong email or wrong password (identical response for both) |
| 401 | `not_authenticated` | missing, malformed, expired or forged token; also a deleted or deactivated account |
| 403 | `account_inactive` | login only: correct password, deactivated account |
| 403 | `permission_denied` | valid token, but the role is not allowed |
| 429 | `rate_limited` | too many failed logins for this account or address |

Every 401 also sends `WWW-Authenticate: Bearer`, and every 429 sends
`Retry-After` with the seconds left. Passwords are stored as Argon2id hashes; the
rules are 12 to 128 characters, not all digits, and not a common password.

### Login rate limiting

Failed logins are counted per account (5) and per client address (20) in a
15-minute window. The next attempt answers **429** until that window ends; a
successful login clears the account's count. The counters live in the
`login_attempts` table, so every worker and container shares them and a restart
does not reset them. Only hashed keys are stored.

The limit is checked before the password is hashed, so a flood is cheap, and an
unknown email is limited exactly like a real one — the 429 never confirms that an
account exists.

Known cost: anyone who knows an address can spend five wrong passwords and keep
that user out for up to 15 minutes. The loose per-address limit and the short
window keep that affordable; a longer lockout would trade a small risk for a real
one.

Behind a reverse proxy, `request.client.host` is the proxy, so all users would
share one budget. `app/api/v1/auth.py:_client_ip` is the one place to change, and
it needs a configured list of trusted proxies — never read `X-Forwarded-For`
without one, because a client can send that header itself.

### Staff accounts

Registration only creates citizens — nobody can grant themselves a role over
HTTP. Create officers and admins from a shell:

```bash
python -m app.scripts.create_user \
  --email officer@city.gov --full-name "Ravi Kumar" --role officer
```

The password is typed at a prompt, not passed as an argument, so it never lands
in shell history. Roles: `citizen`, `officer`, `admin`. Exit codes: `0` created,
`1` email already registered, `2` invalid input.

### Trying it with curl

```bash
curl -X POST localhost:8000/api/v1/auth/register \
  -H 'Content-Type: application/json' \
  -d '{"email":"asha@example.com","full_name":"Asha Rao","password":"correct-horse-battery"}'

TOKEN=$(curl -s -X POST localhost:8000/api/v1/auth/login \
  -d 'username=asha@example.com&password=correct-horse-battery' \
  | python -c 'import json,sys; print(json.load(sys.stdin)["access_token"])')

curl localhost:8000/api/v1/auth/me -H "Authorization: Bearer $TOKEN"
```

## Grievances

| Endpoint | Method | Who | Purpose |
| --- | --- | --- | --- |
| `/api/v1/grievances` | POST | signed-in user | file a complaint |
| `/api/v1/grievances` | GET | signed-in user | list **your own** complaints, newest first |
| `/api/v1/grievances/{id}/status` | PATCH | `officer`, `admin` | change a complaint's status |
| `/api/v1/grievances/{id}/history` | GET | reporter, `officer`, `admin` | the complaint's status history |
| `/api/v1/grievances/{id}/assignment` | PATCH | `officer`, `admin` | set the department and the officer |
| `/api/v1/grievances/queue` | GET | `officer`, `admin` | every complaint, with filters |

File a complaint with a title and a description, and nothing else:

```json
{"title": "Pothole on MG Road", "description": "A deep pothole near the bus stop."}
```

The reporter comes from the token and the status is always `submitted`, so a
client cannot file a complaint in someone else's name or file it as already
resolved. Unrecognised fields are rejected with **422**.

The list always filters on the caller. Query parameters: `limit` (1 to 100,
default 20) and `offset` (default 0). The response is
`{"items": [...], "limit": 20, "offset": 0}`.

Changing the status takes `{"status": "under_review"}` — the stable code, not
the label. Any existing code is accepted; there are no transition rules yet, so
the city's workflow has to be decided before that is added. Setting the status
it already has answers **200** and changes nothing, so a retried request is safe
and adds no history entry.

Every change is recorded in `grievance_status_history`: the status it left, the
status it entered, who did it and when. Filing a complaint writes the first
entry, with no previous status — so the trail answers "when was this filed?" as
well as "who closed it?". History is append-only: there is no edit or delete
route, and the row has a `created_at` but no `updated_at`.

| Status | Code | Meaning |
| --- | --- | --- |
| 400 | `invalid_status` | the status code does not exist; the message lists the valid ones |
| 400 | `invalid_department` | the department does not exist, or is inactive |
| 400 | `invalid_assignee` | the user does not exist, is inactive, or is a citizen |
| 401 | `not_authenticated` | no usable token |
| 403 | `permission_denied` | signed in, but not an officer or admin |
| 404 | `not_found` | no complaint with that id |

```bash
curl -X POST localhost:8000/api/v1/grievances \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"title":"Pothole on MG Road","description":"A deep pothole near the bus stop."}'

curl localhost:8000/api/v1/grievances -H "Authorization: Bearer $TOKEN"

curl -X PATCH localhost:8000/api/v1/grievances/<id>/status \
  -H "Authorization: Bearer $OFFICER_TOKEN" -H 'Content-Type: application/json' \
  -d '{"status":"under_review"}'
```

Read the history with `GET /api/v1/grievances/{id}/history`. The response is
`{"items": [...]}`, newest first:

```json
{
  "items": [
    {
      "id": "…",
      "from_status": "submitted",
      "from_status_label": "Submitted",
      "to_status": "under_review",
      "to_status_label": "Under review",
      "changed_by_id": "…",
      "changed_by_name": "Meera Iyer",
      "created_at": "2026-12-14T10:15:00Z"
    }
  ]
}
```

The reporter may read their own complaint, and officers or admins may read any.
Anyone else gets **404 `not_found`**, not 403 — a 403 would confirm that the id
names a real complaint.

```bash
curl localhost:8000/api/v1/grievances/<id>/history -H "Authorization: Bearer $TOKEN"
```

### Assignment

`PATCH /api/v1/grievances/{id}/assignment` says who owns a complaint. Both keys
are required and may be `null`, so one call assigns, reassigns and unassigns:

```json
{"department_id": "<uuid>", "assigned_officer_id": "<uuid>"}
```

- The department must exist and be active. Retired departments keep their old
  complaints but take no new work.
- The assignee must be an active `officer` or `admin`. A citizen cannot be
  assigned, because work assigned to a citizen is work nobody can see.
- The status is **not** changed. Turning an assignment into `assigned` is a
  transition rule, and those are not decided yet.
- No history entry is written: that trail records status decisions.
- Sending the same values twice answers 200 and writes nothing.

```bash
curl -X PATCH localhost:8000/api/v1/grievances/<id>/assignment \
  -H "Authorization: Bearer $OFFICER_TOKEN" -H 'Content-Type: application/json' \
  -d '{"department_id":"<department-uuid>","assigned_officer_id":"<officer-uuid>"}'
```

### Officer queue

`GET /api/v1/grievances/queue` returns every complaint, newest first. It is for
staff only: the citizen list keeps its own route, so a query parameter cannot
widen "my complaints" into everybody's.

| Query parameter | Meaning |
| --- | --- |
| `status` | only this status code; an unknown code is a 400 |
| `department_id` | only this department; an unknown id returns an empty page |
| `unassigned` | `true`: no officer yet; `false`: an officer has it |
| `limit`, `offset` | paging, as on the citizen list |

The response is `{"items": [...], "limit": 20, "offset": 0}`, with the same
complaint shape as `POST /grievances`.

```bash
curl "localhost:8000/api/v1/grievances/queue?status=submitted&unassigned=true" \
  -H "Authorization: Bearer $OFFICER_TOKEN"
```

Changing the status needs an officer or admin account; create one with
`python -m app.scripts.create_user` (see above).

## Migrations

```bash
alembic revision --autogenerate -m "describe the change"
alembic upgrade head
alembic downgrade -1
```

Read every autogenerated migration before committing it. The URL comes from
`DATABASE_URL` (via `Settings`), never from `alembic.ini`, so no credentials are
committed. New generated files are formatted by ruff automatically.

New model modules must be imported in `alembic/env.py`, otherwise autogenerate
cannot see their tables.

## Configuration

All settings are environment variables, validated at startup by
`app/core/config.py` (`Settings`). See `.env.example` for the full list.

| Variable | Purpose |
| --- | --- |
| `ENV` | `dev`, `test` or `prod` |
| `DEBUG` | SQL echo + FastAPI debug |
| `LOG_LEVEL` | `DEBUG`/`INFO`/`WARNING`/`ERROR`/`CRITICAL` |
| `DATABASE_URL` | **required**, must use `postgresql+asyncpg://` |
| `POSTGRES_*` | used by the compose `db` service and URL interpolation |
| `JWT_SECRET_KEY` | **required**, at least 32 characters; tokens cannot be verified without it |
| `JWT_ALGORITHM` | `HS256` (the only accepted value) |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | token lifetime, default 30 |
| `LOGIN_MAX_FAILURES_PER_EMAIL` | failed logins per account before 429, default 5 |
| `LOGIN_MAX_FAILURES_PER_IP` | failed logins per client address, default 20 |
| `LOGIN_ATTEMPT_WINDOW_MINUTES` | length of the counting window, default 15 |

A missing or malformed value stops the process at startup with a readable error
instead of failing later inside a request. `.env` is gitignored; only
`.env.example` is committed.

## Checks

```bash
ruff check .          # lint (also: ruff format .)
mypy app              # types
pytest                # tests
```

## Health endpoints

| Endpoint | Question | Consumer |
| --- | --- | --- |
| `/api/v1/health/live` | Is the process alive? | container restart policy |
| `/api/v1/health/ready` | Can it serve traffic? (checks Postgres) | load balancer |

`/ready` returns **503** when the database is unreachable, without raising.
