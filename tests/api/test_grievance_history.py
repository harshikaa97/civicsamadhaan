"""API tests for a complaint's status history.

The questions this endpoint has to answer are the ones a citizen actually asks:
"when was my complaint filed?", "who changed it, and to what?", and "why can't I
see somebody else's?". Each of those is checked at the HTTP layer here.
"""

from __future__ import annotations

from datetime import UTC, datetime

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_access_token, hash_password
from app.modules.grievances.models import GrievanceStatus, GrievanceStatusHistory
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


def bearer(user: User) -> dict[str, str]:
    token = create_access_token(subject=str(user.id), role=user.role.value)
    return {"Authorization": f"Bearer {token}"}


async def file_complaint(client: AsyncClient, user: User) -> dict[str, object]:
    response = await client.post("/api/v1/grievances", json=BODY, headers=bearer(user))
    assert response.status_code == 201, response.text
    return response.json()


async def change_status(client: AsyncClient, user: User, grievance_id: object, code: str) -> None:
    response = await client.patch(
        f"/api/v1/grievances/{grievance_id}/status",
        json={"status": code},
        headers=bearer(user),
    )
    assert response.status_code == 200, response.text


async def read_history(
    client: AsyncClient, user: User, grievance_id: object
) -> list[dict[str, object]]:
    response = await client.get(f"/api/v1/grievances/{grievance_id}/history", headers=bearer(user))
    assert response.status_code == 200, response.text
    return response.json()["items"]


# --- what the trail records -------------------------------------------------


async def test_filing_a_complaint_is_the_first_entry(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """The trail starts with the complaint being filed, not with the first switch.

    ``from_status`` is null because nothing preceded it, and the reporter is
    named as the actor — filing is an action too.
    """
    citizen = await make_user(db_session, email="asha@example.com")
    complaint = await file_complaint(client, citizen)

    items = await read_history(client, citizen, complaint["id"])

    assert len(items) == 1
    entry = items[0]
    assert entry["from_status"] is None
    assert entry["from_status_label"] is None
    assert entry["to_status"] == "submitted"
    assert entry["to_status_label"] == "Submitted"
    assert entry["changed_by_id"] == str(citizen.id)
    assert entry["changed_by_name"] == "Asha Rao"
    assert entry["created_at"] is not None


async def test_an_officers_change_is_recorded_with_both_statuses(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    citizen = await make_user(db_session, email="asha@example.com")
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)
    complaint = await file_complaint(client, citizen)

    await change_status(client, officer, complaint["id"], "under_review")

    items = await read_history(client, citizen, complaint["id"])

    assert len(items) == 2
    change = next(item for item in items if item["to_status"] == "under_review")
    assert change["from_status"] == "submitted"
    assert change["from_status_label"] == "Submitted"
    assert change["changed_by_id"] == str(officer.id)
    assert change["changed_by_name"] == "Asha Rao"
    # The officer's email is not exposed: the timeline names people, it does not
    # publish their contact details.
    assert "email" not in " ".join(change.keys())


async def test_repeating_the_current_status_adds_nothing(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """A retried request must not invent an event that did not happen."""
    citizen = await make_user(db_session, email="asha@example.com")
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)
    complaint = await file_complaint(client, citizen)

    await change_status(client, officer, complaint["id"], "submitted")
    await change_status(client, officer, complaint["id"], "submitted")

    items = await read_history(client, citizen, complaint["id"])

    assert len(items) == 1


async def test_a_refused_status_change_leaves_no_entry(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """The row is written in the same transaction as the change, so a 400 writes neither."""
    citizen = await make_user(db_session, email="asha@example.com")
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)
    complaint = await file_complaint(client, citizen)

    rejected = await client.patch(
        f"/api/v1/grievances/{complaint['id']}/status",
        json={"status": "banana"},
        headers=bearer(officer),
    )

    assert rejected.status_code == 400
    items = await read_history(client, citizen, complaint["id"])
    assert len(items) == 1
    assert items[0]["to_status"] == "submitted"


async def test_the_timeline_is_newest_first(client: AsyncClient, db_session: AsyncSession) -> None:
    """Ordering is by ``created_at``, with the id as tiebreaker.

    The timestamps are set by hand here because every row in one test shares the
    transaction's ``now()``: Postgres evaluates it once per transaction, so three
    changes made in a test would otherwise have the same time and only the
    tiebreaker could order them.
    """
    citizen = await make_user(db_session, email="asha@example.com")
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)
    complaint = await file_complaint(client, citizen)
    await change_status(client, officer, complaint["id"], "under_review")
    await change_status(client, officer, complaint["id"], "resolved")

    moments = {
        "submitted": datetime(2026, 1, 1, 9, 0, tzinfo=UTC),
        "under_review": datetime(2026, 1, 2, 9, 0, tzinfo=UTC),
        "resolved": datetime(2026, 1, 3, 9, 0, tzinfo=UTC),
    }
    rows = (
        await db_session.execute(
            select(GrievanceStatusHistory, GrievanceStatus.code)
            .join(GrievanceStatus, GrievanceStatusHistory.to_status_id == GrievanceStatus.id)
            .where(GrievanceStatusHistory.grievance_id == complaint["id"])
        )
    ).all()
    for entry, code in rows:
        entry.created_at = moments[code]
    await db_session.flush()

    items = await read_history(client, citizen, complaint["id"])

    assert [item["to_status"] for item in items] == ["resolved", "under_review", "submitted"]


# --- who may read it --------------------------------------------------------


async def test_another_citizen_gets_404_not_403(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """403 would confirm that the id names a real complaint."""
    asha = await make_user(db_session, email="asha@example.com")
    ravi = await make_user(db_session, email="ravi@example.com")
    complaint = await file_complaint(client, asha)

    response = await client.get(
        f"/api/v1/grievances/{complaint['id']}/history", headers=bearer(ravi)
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


async def test_an_officer_may_read_any_timeline(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    citizen = await make_user(db_session, email="asha@example.com")
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)
    complaint = await file_complaint(client, citizen)

    items = await read_history(client, officer, complaint["id"])

    assert [item["to_status"] for item in items] == ["submitted"]


async def test_an_admin_may_read_any_timeline(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    citizen = await make_user(db_session, email="asha@example.com")
    admin = await make_user(db_session, email="admin@city.gov", role=UserRole.ADMIN)
    complaint = await file_complaint(client, citizen)

    items = await read_history(client, admin, complaint["id"])

    assert [item["to_status"] for item in items] == ["submitted"]


async def test_unknown_complaint_returns_404(client: AsyncClient, db_session: AsyncSession) -> None:
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)

    response = await client.get(
        "/api/v1/grievances/00000000-0000-4000-8000-0000000000ff/history",
        headers=bearer(officer),
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


async def test_history_requires_a_token(client: AsyncClient) -> None:
    response = await client.get("/api/v1/grievances/00000000-0000-4000-8000-0000000000ff/history")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "not_authenticated"


async def test_history_route_is_documented_in_openapi(client: AsyncClient) -> None:
    operation = (await client.get("/openapi.json")).json()["paths"][
        "/api/v1/grievances/{grievance_id}/history"
    ]["get"]

    assert "404" in operation["responses"]
