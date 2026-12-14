"""API tests for the officer queue.

The queue exists because a citizen's list cannot be widened into everybody else's
complaints. These tests check the two halves of that: staff see every complaint
with the filters they asked for, and a citizen cannot reach the route at all.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_access_token, hash_password
from app.modules.departments.models import Department
from app.modules.grievances.models import Grievance
from app.modules.users.models import User, UserRole
from app.modules.users.repository import UserRepository

PASSWORD = "correct-horse-battery"

BODY = {
    "title": "Pothole on MG Road",
    "description": "A deep pothole near the bus stop has been there for two weeks.",
}


async def make_user(
    session: AsyncSession,
    *,
    email: str,
    role: UserRole = UserRole.CITIZEN,
) -> User:
    """Insert a user directly: registration can only create citizens."""
    return await UserRepository(session).create(
        email=email,
        full_name="Asha Rao",
        hashed_password=hash_password(PASSWORD),
        role=role,
    )


async def make_department(
    session: AsyncSession,
    *,
    code: str = "pwd",
    name: str = "Public Works Department",
) -> Department:
    department = Department(name=name, code=code)
    session.add(department)
    await session.flush()
    return department


def bearer(user: User) -> dict[str, str]:
    token = create_access_token(subject=str(user.id), role=user.role.value)
    return {"Authorization": f"Bearer {token}"}


async def file_complaint(client: AsyncClient, user: User, title: str | None = None) -> dict:
    body = {**BODY, **({"title": title} if title else {})}
    response = await client.post("/api/v1/grievances", json=body, headers=bearer(user))
    assert response.status_code == 201, response.text
    return response.json()


async def change_status(client: AsyncClient, user: User, grievance_id: object, code: str) -> None:
    response = await client.patch(
        f"/api/v1/grievances/{grievance_id}/status",
        json={"status": code},
        headers=bearer(user),
    )
    assert response.status_code == 200, response.text


async def assign(
    client: AsyncClient, user: User, grievance_id: object, *, department_id: object = None
) -> None:
    response = await client.patch(
        f"/api/v1/grievances/{grievance_id}/assignment",
        json={"department_id": department_id, "assigned_officer_id": str(user.id)},
        headers=bearer(user),
    )
    assert response.status_code == 200, response.text


async def queue(client: AsyncClient, user: User, **params: object) -> dict:
    response = await client.get("/api/v1/grievances/queue", params=params, headers=bearer(user))
    assert response.status_code == 200, response.text
    return response.json()


# --- who may read it --------------------------------------------------------


async def test_staff_sees_every_complaint(client: AsyncClient, db_session: AsyncSession) -> None:
    asha = await make_user(db_session, email="asha@example.com")
    ravi = await make_user(db_session, email="ravi@example.com")
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)
    await file_complaint(client, asha, title="Pothole near the bus stop")
    await file_complaint(client, ravi, title="Garbage not collected")

    body = await queue(client, officer)

    assert len(body["items"]) == 2
    assert body["limit"] == 20
    assert body["offset"] == 0


async def test_a_citizen_cannot_read_the_queue(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    asha = await make_user(db_session, email="asha@example.com")
    await file_complaint(client, asha)

    response = await client.get("/api/v1/grievances/queue", headers=bearer(asha))

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "permission_denied"


async def test_the_queue_requires_a_token(client: AsyncClient) -> None:
    response = await client.get("/api/v1/grievances/queue")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "not_authenticated"


# --- ordering and paging ----------------------------------------------------


async def test_the_queue_is_newest_first(client: AsyncClient, db_session: AsyncSession) -> None:
    asha = await make_user(db_session, email="asha@example.com")
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)
    older = await file_complaint(client, asha, title="Older complaint here")
    newer = await file_complaint(client, asha, title="Newer complaint here")

    # Explicit times: every row in one test transaction shares ``now()``.
    grievance_older = await db_session.get(Grievance, uuid.UUID(older["id"]))
    grievance_newer = await db_session.get(Grievance, uuid.UUID(newer["id"]))
    assert grievance_older is not None and grievance_newer is not None
    grievance_older.created_at = datetime(2026, 1, 1, 9, 0, tzinfo=UTC)
    grievance_newer.created_at = grievance_older.created_at + timedelta(days=1)
    await db_session.flush()

    body = await queue(client, officer)

    assert [item["id"] for item in body["items"]] == [newer["id"], older["id"]]


async def test_paging_does_not_repeat_rows_with_equal_timestamps(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    asha = await make_user(db_session, email="asha@example.com")
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)
    ids = [
        (await file_complaint(client, asha, title=f"Complaint number {index}"))["id"]
        for index in range(3)
    ]

    first = await queue(client, officer, limit=2, offset=0)
    second = await queue(client, officer, limit=2, offset=2)

    seen = [item["id"] for item in first["items"] + second["items"]]
    assert len(seen) == len(set(seen)) == 3
    assert set(seen) == set(ids)


# --- filters ----------------------------------------------------------------


async def test_filter_by_status(client: AsyncClient, db_session: AsyncSession) -> None:
    asha = await make_user(db_session, email="asha@example.com")
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)
    untouched = await file_complaint(client, asha, title="Still submitted")
    moved = await file_complaint(client, asha, title="Under review now")
    await change_status(client, officer, moved["id"], "under_review")

    body = await queue(client, officer, status="under_review")

    assert [item["id"] for item in body["items"]] == [moved["id"]]
    assert untouched["id"] not in [item["id"] for item in body["items"]]


async def test_unknown_status_filter_is_refused(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)

    response = await client.get(
        "/api/v1/grievances/queue", params={"status": "banana"}, headers=bearer(officer)
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_status"


async def test_filter_by_department(client: AsyncClient, db_session: AsyncSession) -> None:
    asha = await make_user(db_session, email="asha@example.com")
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)
    water = await make_department(db_session, code="water", name="Water Supply")
    roads = await make_department(db_session, code="roads", name="Roads")
    in_water = await file_complaint(client, asha, title="No water since Tuesday")
    await file_complaint(client, asha, title="Broken pavement on the corner")
    await assign(client, officer, in_water["id"], department_id=str(water.id))

    body = await queue(client, officer, department_id=str(roads.id))

    assert body["items"] == []

    body = await queue(client, officer, department_id=str(water.id))
    assert [item["id"] for item in body["items"]] == [in_water["id"]]


async def test_an_unknown_department_filter_returns_an_empty_page(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """A filter that matches nothing is not an error."""
    asha = await make_user(db_session, email="asha@example.com")
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)
    await file_complaint(client, asha)

    body = await queue(client, officer, department_id=str(uuid.uuid4()))

    assert body["items"] == []


async def test_unassigned_filter(client: AsyncClient, db_session: AsyncSession) -> None:
    asha = await make_user(db_session, email="asha@example.com")
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)
    waiting = await file_complaint(client, asha, title="Nobody has this one")
    taken = await file_complaint(client, asha, title="Somebody took this one")
    await assign(client, officer, taken["id"])

    unassigned = await queue(client, officer, unassigned="true")
    assigned = await queue(client, officer, unassigned="false")

    assert [item["id"] for item in unassigned["items"]] == [waiting["id"]]
    assert [item["id"] for item in assigned["items"]] == [taken["id"]]


async def test_filters_combine(client: AsyncClient, db_session: AsyncSession) -> None:
    asha = await make_user(db_session, email="asha@example.com")
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)
    department = await make_department(db_session)
    wanted = await file_complaint(client, asha, title="Water leak by the school")
    other = await file_complaint(client, asha, title="Broken bench in the park")
    await change_status(client, officer, wanted["id"], "in_progress")
    await change_status(client, officer, other["id"], "in_progress")
    await assign(client, officer, wanted["id"], department_id=str(department.id))

    body = await queue(
        client, officer, status="in_progress", department_id=str(department.id), unassigned="false"
    )

    assert [item["id"] for item in body["items"]] == [wanted["id"]]
