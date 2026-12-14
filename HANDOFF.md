# CivicSamadhaan — Handoff Document

**Project:** AI-powered civic grievance management platform (backend)
**Version:** 0.1.0 · **Status:** foundation, authentication, the grievance
endpoints, status history, assignment and the officer queue are complete and
verified. No production deployment yet.
**Written:** 14 December 2026, from the code in this archive.

This document is for the next developer. It says what the system must do, how it
is built, what works, what does not, and what to build next. Read sections 4 and
5 before touching code.

---

## 1. Project requirements

### 1.1 Product goal

A city resident files a complaint (a pothole, a broken streetlight, a missed
garbage pickup). The system records it, routes it to the right department, and
tells the citizen what happened. Officers work a queue and move complaints
through a workflow. Later, an AI model reads the text and suggests the category
and the department.

### 1.2 Users and roles

| Role | Who | May do |
| --- | --- | --- |
| `citizen` | any resident | register, log in, file complaints, read their own complaints |
| `officer` | municipal staff | everything a citizen may do, plus change a status, assign a complaint and work the queue |
| `admin` | system owner | everything an officer may do; will get user and department management |

Roles are a database enum. Nobody can grant themselves a role over HTTP: staff
accounts are created from a shell command.

### 1.3 Functional requirements

Done:

- FR-1 Registration with email and password. Anyone may register; the role is
  always `citizen`.
- FR-2 Login with email and password; a short-lived bearer token is returned.
- FR-3 Read the signed-in account.
- FR-4 Role-based access control on protected routes.
- FR-5 Rate limiting of failed logins, per account and per client address.
- FR-6 File a complaint. The reporter is the caller; the status is always
  `submitted`.
- FR-7 List your own complaints, newest first, with paging.
- FR-8 Officers and admins change a complaint's status.
- FR-9 Record who changed a status, when, and from what; show the record to the
  reporter and to staff.
- FR-10 Assign a complaint to a department and an officer; clear either again.
- FR-11 Officer queue: every complaint, filtered by status, department and
  assignment, newest first with paging.

Not done yet (see section 7 for order):

- FR-12 AI text classification and department suggestion.
- FR-13 Citizen notifications (email or SMS) on status change.
- FR-14 Attachments (photos) and location.
- FR-15 Staff account management and department management over HTTP.
- FR-16 Token revocation, refresh tokens, password reset.
- FR-17 Frontend.

### 1.4 Non-functional requirements

| Area | Requirement |
| --- | --- |
| Security | Passwords hashed with Argon2id. Secrets only from the environment. No secret in the repository or in a log. No user enumeration on login. Rate limits on login. |
| Correctness | Real PostgreSQL in tests, never SQLite. Schema changes only through Alembic. |
| Maintainability | One feature per module. Fixed layering. Small files. No abstraction without a current need. |
| Operability | Liveness and readiness endpoints. Docker image and compose stack. Settings validated at startup. |
| Documentation | README for the user; a comment explains each non-obvious decision and its cost. |

### 1.5 Constraints from the project owner

- Explain the design before implementing. Stop at each checkpoint.
- Do not generate the whole application in one step.
- Prefer simple, maintainable code over unnecessary abstractions.
- Never commit real secrets.
- This is also a learning project: explain unfamiliar concepts.

---

## 2. Current architecture

### 2.1 Shape

A **modular monolith**. One deployable process, one database, and hard borders
between features inside the code. Each feature owns its models, schemas,
repository, service and router.

```
HTTP request
   │
   ▼
app/api/v1/<feature>.py      router: parse input, declare who may call, return
   │
   ▼
app/modules/<feature>/service.py   policy: which values, which decisions, commit
   │
   ▼
app/modules/<feature>/repository.py  SQL only; flush, never commit
   │
   ▼
app/modules/<feature>/models.py   SQLAlchemy models
```

Rules that hold across the codebase:

- **A layer talks only to the layer below it.** A service never imports FastAPI.
  A repository never decides policy.
- **Services own the commit.** A request may touch several repositories, and only
  the use case knows when the work is complete. A repository flushes so that
  constraints and defaults apply inside the transaction.
- **Errors are exceptions, not return values.** `AppError` subclasses carry the
  HTTP status and a stable error code. One handler turns any of them into the
  standard envelope.
- **Authorisation is declared at the route.** `CurrentUserDep` and
  `require_roles(...)` live in `app/api/deps.py`. Row-level rules (if any appear
  later) belong in the service.

### 2.2 Request lifecycle

1. `app.main.create_app()` builds the app: calls `load_all_models()`, configures
   logging, registers exception handlers, mounts `api_router` under
   `/api/v1`.
2. FastAPI resolves the route's dependencies. `get_db` opens one session per
   request. `get_current_user` decodes the bearer token and loads the user row.
3. The router calls the service with plain Python values (a `User` row, a
   Pydantic model).
4. The service calls repository methods, decides, and commits.
5. The router returns an ORM object; `response_model` turns it into JSON.
6. `get_db` closes the session. An uncommitted transaction rolls back.

### 2.3 Error contract

Every error, including FastAPI's own validation and 404 errors, uses one shape:

```json
{"error": {"code": "not_found", "message": "Grievance 42 not found."}}
```

`code` is stable and machine-readable; `message` may change. Validation errors
add a `details` array.

| Status | Code | Raised by |
| --- | --- | --- |
| 400 | `invalid_assignee` | assignment: no such user, inactive account, or not staff |
| 400 | `invalid_department` | assignment: no such department, or a retired one |
| 400 | `invalid_status` | grievances service: unknown status code (a status change or a queue filter) |
| 401 | `invalid_credentials` | login: unknown email or wrong password (one response for both) |
| 401 | `not_authenticated` | token guard: missing, malformed, expired, forged, deleted or deactivated user |
| 403 | `account_inactive` | login: correct password, deactivated account |
| 403 | `permission_denied` | role guard |
| 404 | `not_found` | grievances service: unknown id |
| 409 | `email_already_registered` | registration |
| 422 | `validation_error` | request schema |
| 429 | `rate_limited` | login throttle, with `Retry-After` |
| 500 | `internal_error` | unexpected bug; details go to the log only |

### 2.4 Data model

Six tables. All primary keys are UUIDs generated in Python. Every table carries
`created_at` as a timezone-aware timestamp stamped by the database. Every table
except `grievance_status_history` also carries `updated_at`.

```
users ──────────────┐
  id, email (unique, lower-cased), full_name, phone,
  role (enum: citizen|officer|admin), hashed_password (nullable),
  is_active
                    │ reporter_id (RESTRICT)      assigned_officer_id (SET NULL)
                    ▼                                     ▼
departments ──► grievances ◄──── grievance_statuses
  id, name, code   id, title, description,      id, code (unique), label,
  (both unique),   status_id (RESTRICT),          description, sort_order,
  description,     department_id (SET NULL),      is_terminal
  contact_email,   reporter_id, assigned_officer_id
  is_active

grievance_status_history  (append-only; never updated, never deleted alone)
  id, grievance_id (CASCADE), from_status_id (nullable, RESTRICT),
  to_status_id (RESTRICT), changed_by_id (RESTRICT), created_at
  INDEX (grievance_id, created_at)

login_attempts  (one row per throttling bucket)
  id, scope ('email'|'ip'), key (SHA-256 hex),
  failure_count, window_started_at, blocked_until
  UNIQUE (scope, key)
```

Why the two lookup types differ: a **role** is a permission the code branches on,
so it is a native enum and a typo is impossible. A **status** is workflow data an
administrator may extend without a deployment, so it is a table with seeded rows
(`submitted`, `under_review`, `assigned`, `in_progress`, `resolved`, `rejected`,
`closed`).

### 2.5 Public API

| Method | Path | Who | Purpose |
| --- | --- | --- | --- |
| GET | `/api/v1/health/live` | anyone | is the process alive |
| GET | `/api/v1/health/ready` | anyone | can it reach Postgres |
| POST | `/api/v1/auth/register` | anyone | create a citizen account |
| POST | `/api/v1/auth/login` | anyone | OAuth2 password form → JWT |
| GET | `/api/v1/auth/me` | signed-in | the account behind the token |
| POST | `/api/v1/grievances` | signed-in | file a complaint |
| GET | `/api/v1/grievances` | signed-in | own complaints, newest first |
| GET | `/api/v1/grievances/queue` | officer, admin | every complaint, filtered |
| PATCH | `/api/v1/grievances/{id}/status` | officer, admin | change the status |
| PATCH | `/api/v1/grievances/{id}/assignment` | officer, admin | set or clear the department and officer |
| GET | `/api/v1/grievances/{id}/history` | reporter, officer, admin | every change to the status, newest first |

The queue route is declared before the `/{id}` routes, so `queue` is read as a
path of its own and not as a grievance id.

Interactive documentation is at `/docs`. Login there with the Authorize button.

### 2.6 Security model

- Passwords: Argon2id through `pwdlib`. 12–128 characters, not all digits, not in
  a small blocklist. Hashing runs in a worker thread so it does not block the
  event loop.
- Tokens: HS256 JWT, 30 minutes, `sub` = user id, `role` claim present but never
  used for authorisation.
- The guard loads the user row on every request. A deleted or deactivated account
  fails immediately, even with an unexpired token. The role is read from the row,
  so a demotion takes effect at once.
- Login failures: identical response and identical CPU cost for an unknown email
  and a wrong password. The 429 is keyed on the submitted email, so it reveals
  nothing about whether the account exists.
- Rate limit: 5 failures per account and 20 per client address in a 15-minute
  window, stored in Postgres so all workers share it and a restart does not clear
  it. Only SHA-256 digests of the keys are stored.
- Secrets: `JWT_SECRET_KEY` is required, at least 32 characters, and documented
  placeholder values are refused at startup. `repr=False` keeps secrets out of
  logs and tracebacks.

---

## 3. Existing file structure

```
civicsamadhaan/
├── HANDOFF.md                    this document
├── README.md                     user-facing guide: setup, endpoints, errors, settings
├── pyproject.toml                dependencies, ruff, pytest, mypy configuration
├── alembic.ini                   Alembic config; the URL comes from Settings, not here
├── Dockerfile                    two-stage build, non-root runtime user
├── docker-compose.yml            Postgres + API with hot reload
├── .env.example                  every setting, with the placeholder secret
├── .dockerignore / .gitignore
│
├── alembic/
│   ├── env.py                    async migrations; imports every model module
│   └── versions/
│       ├── 797a1757ccae_create_health_checks_table.py   (first, later dropped)
│       ├── 4a50f525c0e7_create_core_domain_tables.py    core tables + status seed
│       ├── a1eba73e0d2a_drop_health_checks_table.py     scaffold cleanup
│       ├── 3c9f2b7a1d54_add_login_attempts.py           rate-limit table
│       └── c5d2e81f6a37_add_grievance_status_history.py status history (head)
│
├── app/
│   ├── main.py                   create_app(), lifespan, model registration
│   ├── core/
│   │   ├── config.py             Settings (env vars, validated) + get_settings()
│   │   ├── exceptions.py         AppError hierarchy, handlers, error envelope
│   │   ├── logging.py            log configuration
│   │   └── security.py           password hashing, JWT encode/decode
│   ├── db/
│   │   ├── base.py               DeclarativeBase + naming convention
│   │   ├── mixins.py             UUID primary key, timestamps
│   │   ├── models.py             load_all_models(): imports every model module
│   │   └── session.py            engine, session factory, get_db dependency
│   ├── api/
│   │   ├── deps.py               oauth2 scheme, get_current_user, require_roles
│   │   └── v1/
│   │       ├── router.py         the one place the URL tree is assembled
│   │       ├── health.py         /live, /ready
│   │       ├── auth.py           /register, /login, /me
│   │       └── grievances.py     POST, GET, GET queue, PATCH status/assignment, GET history
│   ├── modules/
│   │   ├── users/                models, schemas, repository, service, throttle, errors
│   │   ├── departments/          model and repository (no endpoints yet)
│   │   └── grievances/           models, schemas, repository, service, errors
│   └── scripts/
│       └── create_user.py        CLI: create an officer or admin account
│
└── tests/
    ├── conftest.py               Postgres fixture, migrations once, rollback per test
    ├── test_config.py            settings validation
    ├── test_db.py                engine and session basics
    ├── test_security.py          hashing and tokens
    ├── test_user_schemas.py      registration and password rules
    ├── test_users_repository.py  queries
    ├── test_models.py            schema, constraints, seed rows, relationships
    ├── test_grievance_history_concurrency.py  row lock, two connections
    ├── test_grievance_assignment_concurrency.py  assignment lock, two connections
    ├── test_mapper_registry.py   every model is registered on every startup path
    ├── test_login_throttle.py    limiter unit tests
    ├── api/test_health.py
    ├── api/test_auth.py
    ├── api/test_login.py
    ├── api/test_login_rate_limit.py
    ├── api/test_guards.py
    ├── api/test_grievances.py
    ├── api/test_grievance_history.py
    ├── api/test_grievance_assignment.py
    ├── api/test_grievance_queue.py
    └── scripts/test_create_user.py
```

---

## 4. Implemented functionality

### 4.1 Endpoints

**Registration** — `POST /api/v1/auth/register` → 201 `UserRead`.
Accepts email, full name, optional phone, password. Rejects an unknown field
(`role`, for example) with 422. Duplicate email → 409. Argon2 hashing runs in a
worker thread; the service also catches the unique-constraint race and reports the
same 409.

**Login** — `POST /api/v1/auth/login` → 200 `TokenResponse`.
OAuth2 form body (`username` = email, `password`). Order of checks: rate limit,
then user lookup with a dummy hash for timing parity, then password, then
`is_active`. Returns `access_token`, `token_type`, `expires_in`. Unknown email and
wrong password both give 401 `invalid_credentials`. A correct password on a
deactivated account gives 403 `account_inactive`. A successful login clears the
account's failure counter and leaves the address counter alone.

**Current user** — `GET /api/v1/auth/me` → 200 `UserRead`.
Proves the whole guard path. Never returns a hash: the schema has no such field.

**File a complaint** — `POST /api/v1/grievances` → 201 `GrievanceRead`.
Title 3–200 characters, description 10–10000, both trimmed. The reporter comes
from the token and the status is looked up by code (`submitted`). If the seed row
is missing, the service raises a server error instead of writing a status-less
row.

**List own complaints** — `GET /api/v1/grievances` → 200
`{"items": [...], "limit": 20, "offset": 0}`.
Filtered on the caller's id. `limit` 1–100 (default 20), `offset` ≥ 0. Sorted by
`created_at DESC, id DESC`; the id makes paging stable when timestamps are equal.

**Change status** — `PATCH /api/v1/grievances/{id}/status` → 200 `GrievanceRead`.
Officer or admin only, via `require_roles`. Body is `{"status": "<code>"}`. Unknown
id → 404. Unknown code → 400 with the valid codes in the message. Setting the
current status returns 200 and writes no history row.

The service locks the grievance row with `SELECT ... FOR UPDATE` before it reads
the old status. Two officers at the same moment therefore queue: the second waits
for the first commit, then reads the new status. Every history row states the
true previous status, and the last commit wins.

**Status history** — `GET /api/v1/grievances/{id}/history` → 200 `{"items": [...]}`,
newest first. Each item gives `from_status`, `to_status`, `changed_by` and
`created_at`. The first item has `from_status: null`: the complaint was created.
The reporter and staff may read the list. Another citizen gets 404, not 403, so
the endpoint does not reveal that the id exists. The list is not paged; a
complaint has a few dozen changes at most.

**Assign a complaint** — `PATCH /api/v1/grievances/{id}/assignment` → 200
`GrievanceRead`. Officer or admin only. The body has both `department_id` and
`assigned_officer_id`; both keys are required and either may be `null`. One call
therefore assigns, reassigns or unassigns, and sending the same body twice
changes nothing. The department must exist and be active (400
`invalid_department`). The assignee must exist, be active and be an officer or an
admin (400 `invalid_assignee`). The status does not change and no history row is
written: the trail records status decisions only. The row is locked with
`SELECT ... FOR UPDATE` first, so two officers assigning at the same moment take
turns, and the response describes the row as it finally stands.

**Officer queue** — `GET /api/v1/grievances/queue` → 200 `GrievanceList`.
Officer or admin only. All filters are optional and can be combined: `status`
(a code; an unknown code is 400 `invalid_status`, the same answer a status change
gives), `department_id` (an id nobody recognises matches nothing and returns an
empty page), `unassigned` (`true` or `false`), plus `limit` (1–100, default 20)
and `offset`. Sorted by `created_at DESC, id DESC`, newest first. Every officer
may see every complaint; there is no per-officer restriction yet.

### 4.2 Other delivered pieces

- **Health probes.** `/live` never touches the database. `/ready` checks Postgres
  and answers 503 without raising.
- **Staff CLI.** `python -m app.scripts.create_user --email ... --full-name ...
  --role officer`. Password typed twice at a prompt, never an argument. Exit 0
  created, 1 duplicate, 2 invalid input.
- **Migrations.** Five revisions; the head is `c5d2e81f6a37`. The status seed
  uses deterministic UUIDs so a re-created database looks identical.
- **Docker.** Two-stage image, non-root user, `pg_isready` healthcheck on the
  database, liveness probe on the API.
- **Tests.** 236 test cases, all passing. Every test runs against real PostgreSQL
  inside a transaction that is rolled back, so tests cannot see each other's rows.
  Four concurrency tests use two separate connections, because a row lock only
  blocks another transaction: three for a status change, one for an assignment.
- **Docs.** README covers setup, endpoints, error codes, settings, and curl
  examples for every route.

### 4.3 Verification status

Last full run:

| Check | Result |
| --- | --- |
| `ruff check .` | pass |
| `ruff format --check .` | pass, 71 files |
| `mypy app` | pass, 38 source files |
| `pytest -q -W error::Warning` | 236 passed |
| `alembic heads` | `c5d2e81f6a37 (head)` |
| Live HTTP run | register 201, login 200, create 201, bad-field 422, citizen PATCH 403, officer PATCH 200, repeat 200 with unchanged timestamp, bad status 400 |
| Zip | integrity OK |

Not verified, and why:

- **The two Milestone 2 routes against a running server.** The local server was
  started before those routes existed, so they were exercised by the API tests
  only, not by a live HTTP run. Restart the server before trying them by hand.
- **Docker build and compose.** The sandbox has no Docker binary and no permission
  to install one. The Dockerfile and compose file are unbuilt. Build them locally
  before trusting them.
- **A reverse proxy in front of the API.** Not tested; see the IP caveat in
  section 5.

---

## 5. Incomplete functionality

Ordered by what blocks a pilot.

1. **No transition rules.** Any existing status can be set from any other,
   including backwards out of `resolved`. The allowed moves are city policy and
   were deliberately left undecided rather than guessed. Assignment does not
   change the status either, so a complaint can be assigned while it still reads
   `submitted`.
2. **Assignment is not recorded.** Who assigned a complaint, to whom, and when,
   leaves no trace. The history table holds status decisions only, and no
   separate audit table exists yet.
3. **Any officer may assign any complaint.** There is no department scoping, no
   "take from the queue" claim and no rule that only the owner may work it.
4. **No AI triage.** The product's headline feature does not exist. No queue, no
   worker, no model, no `pgvector` extension.
5. **No notifications.** A citizen has to poll the list to learn about a change.
6. **No attachments or location.** A pothole complaint has no photo and no
   coordinates.
7. **No staff or department management over HTTP.** New officers need shell
   access. Departments have a model and a repository but no endpoints, so a
   deployment cannot add its own.
8. **No token revocation and no refresh.** A token works until it expires, even
   after logout (there is no logout). Thirty minutes is the only limit on a stolen
   token.
9. **No password reset.** A user who forgets a password cannot recover the
   account.
10. **The client address behind a proxy is wrong.** `request.client.host` is the
    proxy's address, so every user would share one rate-limit budget. Reading
    `X-Forwarded-For` without a configured trusted-proxy list would be worse:
    a client can send that header itself. `app/api/v1/auth.py:_client_ip` is the
    single place to fix it.
11. **No cleanup job for `login_attempts`.** Rows older than two windows are
    deleted on each failure, so the table stays small in practice. A long idle
    period leaves rows behind, which is harmless but untidy.
12. **No CI.** Nothing runs the checks automatically. The repository has git
    history, but no pipeline runs ruff, mypy and pytest on a push.
13. **No OpenAPI-generated client,** no pagination on `total`, no cursor paging,
    no free-text search, no sorting options.
14. **No metrics or tracing.** Logs are structured enough to debug a request, but
    there is no request id, no latency metric and no error rate.
15. **No data retention or deletion policy.** `grievances.reporter_id` is
    RESTRICT on purpose, so deleting a user is blocked while their complaints
    exist. A privacy request needs a designed answer.

---

## 6. Technical decisions and dependencies

### 6.1 Decisions worth keeping

| Decision | Why | Cost accepted |
| --- | --- | --- |
| Modular monolith | One deployable unit on a small team; module borders keep the option to split later | None meaningful at this size |
| Feature-first modules | Everything about complaints is in one folder; the user model does not import the grievance router | A little repetition between modules |
| Router → service → repository → model | Each layer is testable alone; policy is not mixed with SQL or HTTP | More files than a single-file app |
| Async SQLAlchemy 2.0 + asyncpg | The workload is I/O bound; async keeps one worker useful under load | Every DB call must be awaited; lazy loading fails in async code |
| Real PostgreSQL in tests | Enums, `timestamptz`, constraints and partial indexes are part of the design; SQLite would test a different system | Tests need Docker, or `TEST_DATABASE_URL` |
| Transaction rollback per test | Fast, isolated, no cleanup code | Tests cannot assert on commits; `now()` is constant inside one transaction |
| UUID primary keys | Ids known before insert; no enumeration of a public register; mergeable across environments | 16 bytes per key, less index locality |
| Role as a native enum | Code branches on it, so a typo must be impossible | Adding a role needs a migration |
| Status as a seeded table | Workflow data changes per deployment without a release | An extra join on reads (eager-loaded) |
| Error envelope | Clients get one shape for every failure | A small handler layer |
| Service owns the commit | Multi-repository use cases stay atomic | The rule must be remembered in every service |
| Argon2id via `pwdlib` | Current password-hashing recommendation, no hand-rolled crypto | ~60 ms per hash, moved off the event loop |
| HS256 JWT, pinned algorithm | Simple, stateless, one secret to manage; the decoder never trusts the token's header | No revocation; see gaps |
| Rate limit in Postgres | Shared by all workers, survives restart, no extra service | A write on each failure |
| Fixed window, block until it ends | Retrying cannot extend a lockout; a user always recovers | A burst at a window edge is possible |
| Unique constraint is the truth, pre-check is advice | Two concurrent registrations cannot both win | A savepoint and an `IntegrityError` branch |
| `load_all_models()` at every entry point | Fixes a real 500 found in testing: relationships resolve by name on first query | One extra import list to maintain |
| Settings read from the environment only | One place that spells a variable name; startup fails loudly | `.env` must exist, or variables must be exported |
| Status history is append-only | A civic record must not change after the fact: no `updated_at`, no UPDATE path, no DELETE route | A wrong entry is corrected by a new entry, not an edit |
| History row in the same transaction as the change | Either both rows exist or neither does; a failed change leaves no history | The history write cannot be retried on its own |
| `SELECT FOR UPDATE` on the grievance row | Without a lock two officers read the same old status, so one history row would be wrong | The change holds a row lock until commit, so the transaction must stay short |
| `FOR UPDATE` query without a join | A locked join returned NULL status columns after the lock wait (see 6.5) | The service reads the status in a second, small query |
| Assignment body states both fields | One call assigns, reassigns and unassigns; a repeat is harmless | The client must send both keys, so `{}` is a 422 |
| Assignment writes no history row | The trail records status decisions; routing work elsewhere is a different fact | Who assigned what, and when, is not recorded yet |
| Assignment takes the same row lock | Two officers assigning at once take turns, so each response describes a settled row | The assignment transaction must stay short |
| One `STAFF_ROLES` constant | The status route, the queue route and the assignee check cannot drift apart | A new staff role needs one edit, not three |
| Queue is a route of its own | It has no reporter filter, so no query parameter can widen the citizen list | One more route and service method to keep in step |

### 6.2 Runtime and development dependencies

| Package | Version | Role |
| --- | --- | --- |
| Python | 3.12+ | runtime |
| fastapi | ≥0.115 | HTTP framework, OpenAPI, dependency injection |
| uvicorn[standard] | ≥0.32 | ASGI server |
| sqlalchemy[asyncio] | ≥2.0.36, <2.1 | ORM and query builder |
| asyncpg | ≥0.30 | PostgreSQL driver |
| alembic | ≥1.14 | schema migrations |
| pydantic-settings | ≥2.6, <3 | typed settings from environment |
| pwdlib[argon2] | ≥0.2.1 | password hashing |
| PyJWT | ≥2.9 | token encode/decode |
| email-validator | ≥2.2 | required by `EmailStr` |
| python-multipart | ≥0.0.12 | OAuth2 form parsing |
| PostgreSQL | 16 (image `postgres:16-alpine`) | database |
| pytest, pytest-asyncio | ≥8.3, ≥0.24 | tests |
| httpx | ≥0.28 | async test client |
| testcontainers[postgres] | ≥4.9 | throwaway database by default |
| ruff | ≥0.8 | lint and format |
| mypy | ≥1.13 | static types |

### 6.3 Settings

| Variable | Required | Default | Notes |
| --- | --- | --- | --- |
| `DATABASE_URL` | yes | — | must start `postgresql+asyncpg://` |
| `JWT_SECRET_KEY` | yes | — | ≥32 characters; placeholders refused |
| `JWT_ALGORITHM` | no | `HS256` | the only accepted value |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | no | `30` | 1–1440 |
| `LOGIN_MAX_FAILURES_PER_EMAIL` | no | `5` | 1–100 |
| `LOGIN_MAX_FAILURES_PER_IP` | no | `20` | 1–1000 |
| `LOGIN_ATTEMPT_WINDOW_MINUTES` | no | `15` | 1–1440 |
| `ENV` | no | `dev` | `dev`, `test`, `prod` |
| `DEBUG` | no | `false` | SQL echo and FastAPI debug |
| `LOG_LEVEL` | no | `INFO` | |
| `API_V1_PREFIX` | no | `/api/v1` | normalised |
| `POSTGRES_*` | no | see `.env.example` | used by compose and URL interpolation |
| `TEST_DATABASE_URL` | no | — | skips testcontainers; must be a dedicated database |

### 6.4 Commands

```bash
# setup
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env    # then replace JWT_SECRET_KEY and the password

# database
alembic upgrade head
alembic downgrade -1

# run
uvicorn app.main:app --reload

# checks
ruff check . && ruff format --check .
mypy app
pytest

# tests without Docker
TEST_DATABASE_URL=postgresql+asyncpg://user:pass@localhost:5432/civic_test pytest

# staff account
python -m app.scripts.create_user --email officer@city.gov --full-name "Ravi Kumar" --role officer
```

### 6.5 Lessons already paid for

These are failures that happened in this project. Do not repeat them.

1. **`MissingGreenlet` on a lazy relationship.** Async code cannot lazy-load
   outside a query. Every response path eager-loads what it serialises
   (`joinedload(Grievance.status)`).
2. **`MissingGreenlet` on `updated_at` after an UPDATE.** A column with
   `onupdate=func.now()` is unknown after the write, so SQLAlchemy expires it.
   The service re-reads the row after the commit.
3. **`failed to locate a name` on the first query.** Relationships resolve by
   class name. If a model module is never imported, the first query fails with a
   500. `load_all_models()` runs in `create_app()`, `alembic/env.py` and the CLI.
4. **A commit inside the rate limiter.** A failed login raises, and the request
   would roll back its own counter. The limiter commits deliberately, at the
   service boundary.
5. **Mocked database tests hid a startup bug.** The mapper-registry failure only
   appeared against a real process. Tests use real Postgres for this reason.
6. **`FOR UPDATE` with an eager-loaded join returned NULL columns.** A
   `select(Grievance).with_for_update().options(joinedload(Grievance.status))`
   gave `status = None` after the lock wait in a second connection, so the
   history row had no `from_status_id`. The lock query now reads the grievance
   row alone; the status comes from a separate query after the lock.
7. **A locked row without its relationship breaks the response.** The no-op
   path returned a row whose `status` was never loaded, and serialisation raised
   `MissingGreenlet`. The no-op path re-reads the row with `get()` before it
   returns.
8. **`now()` is the transaction start time.** Rows written in one transaction
   share `created_at`, so history order is not visible inside a single test
   transaction. Tests that check order set timestamps explicitly.

---

## 7. Remaining implementation roadmap

Each milestone is additive: a new table or endpoint, never a rewrite. Each ends
with the full check set and a fresh archive.

### Milestone 1 — Status history (done)

Done on branch `milestone-1-status-history`. Migration `c5d2e81f6a37`;
`GET /grievances/{id}/history`; `PATCH .../status` writes one row under a row
lock. Two changes from the plan below: the `note` column is deferred (no writer
wants one yet) and there is no backfill, because a backfill would invent actors
and timestamps.

- ~~New table `grievance_status_history`: grievance id, old status id (nullable),
  new status id, changed by (user id), note (nullable), created_at.~~
- ~~`PATCH /grievances/{id}/status` writes one history row in the same transaction.~~
- ~~`GET /grievances/{id}/history` for the reporter and for staff.~~
- ~~Migration with a `down_revision` on `3c9f2b7a1d54`.~~
- ~~Acceptance: a citizen can see every change to their complaint, with who and
  when; a failed status change writes no history.~~

### Milestone 2 — Assignment and the officer queue (done)

Done on branch `milestone-2-assignment-queue`, commit `93592f0`, with no new
migration: the columns were already in `4a50f525c0e7`, so this milestone is code
and tests only. Differences from the plan below: the assignee may be an `admin`
as well as an `officer`, and an assignment writes no history row and leaves the
status alone, because both were decisions for milestone 3.

- ~~`PATCH /grievances/{id}/assignment` (officer or admin): department and officer.~~
  Both keys are required and nullable, so the same call assigns, reassigns and
  unassigns. An unknown or inactive department is 400 `invalid_department`; an
  unknown, inactive or non-staff user is 400 `invalid_assignee`.
- ~~`GET /grievances/queue` for staff: filters (status, department, unassigned),
  paging, newest first. This is why the citizen list keeps its own route.~~
- ~~Validate that the chosen officer has the `officer` role and is active.~~
- ~~Acceptance: an officer can find unassigned complaints and take one; a citizen
  still sees only their own.~~

### Milestone 3 — Workflow rules

- Decide the allowed transitions with the city. Encode them as data (a
  `status_transitions` table) or as a constant map.
- Reject a move that is not allowed with 409 `invalid_transition`.
- Acceptance: `resolved` cannot be set from `submitted`; a closed complaint cannot
  be reopened without an explicit admin override.

### Milestone 4 — AI triage

- Add `pgvector` and an embedding column for complaints.
- Pick the model and provider; keep the call behind an interface so a local model
  can replace it.
- A background worker (Celery or arq) picks up new complaints, classifies them,
  and writes a suggested department and category with a confidence score.
- Never auto-assign on low confidence; queue for a human.
- Acceptance: a new complaint gets a suggestion within a minute; a provider
  outage leaves the complaint untouched and logged, not lost.

### Milestone 5 — Notifications

- Email first. One provider, one interface, retries with a cap.
- Notify on status change and on assignment. Respect `is_active`.
- Acceptance: a status change produces one email; a provider failure is retried
  and then recorded.

### Milestone 6 — Hardening

- Trusted-proxy setting and a correct `_client_ip`.
- Token revocation (a `token_version` on the user, or a denylist) and refresh
  tokens; then logout.
- Password reset via a signed, single-use, short-lived token.
- A CI pipeline that runs ruff, mypy and pytest on every push.
- Metrics and a request id in every log line.
- Retention and deletion policy for complaints and accounts.

### Milestone 7 — Attachments and location

- Object storage (S3-compatible), presigned upload, size and type limits.
- Latitude and longitude with a PostGIS point; a map view comes later.

### Milestone 8 — Frontend

- Citizen: register, log in, file, list, track.
- Staff: queue, filters, status changes, history.
- Admin: users and departments.

---

## Appendix A — First hour as the new owner

1. `pip install -e ".[dev]"`, copy `.env.example` to `.env`, set a real secret.
2. `docker compose up -d db`, then `alembic upgrade head`.
3. Run `ruff check .`, `mypy app`, `pytest`. All three must pass before any change.
4. Open `/docs`, register a user, log in with the Authorize button, file a
   complaint, list it.
5. Create an officer with the CLI, log in as that officer, change the status,
   list `/api/v1/grievances/queue`, and assign the complaint to a department and
   to that officer.
6. Read `app/modules/grievances/service.py` and `app/api/deps.py`. Those two files
   explain most of the system's policy.
7. Read `tests/conftest.py` before writing a test. The transaction rollback rule
   explains why some assertions look unusual.

## Appendix B — Repository state

- Version 0.1.0. Git is in use: the verified baseline is commit `a014014` on
  `main`. Milestone 1 is `71fe7e6` on `milestone-1-status-history`. Milestone 2
  is `93592f0` on `milestone-2-assignment-queue`. Nothing is pushed.
- 236 test cases, all green at handoff.
- Migration head: `c5d2e81f6a37`. Milestone 2 added no migration.
- The zip holds the whole project: source, tests, migrations, Docker files,
  README and this document. It excludes `.venv`, caches and `.env`.
