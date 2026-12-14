"""API tests for the grievances module.

The three rules that matter are tested here at the HTTP layer, because that is
where they can actually break: who the reporter is (from the token, never the
body), what the list can show (only the caller's rows), and who may change a
status (officers and admins, by role from the row).
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_access_token, hash_password
from app.modules.grievances.models import Grievance, GrievanceStatus
from app.modules.users.models import User, UserRole
from app.modules.users.repository import UserRepository

PASSWORD = "correct-horse-battery"
CITIZEN_EMAIL = "citizen@example.com"

BODY = {
    "title": "Pothole on MG Road",
    "description": "A deep pothole near the bus stop has been there for two weeks.",
}


async def make_user(
    session: AsyncSession,
    *,
    email: str = CITIZEN_EMAIL,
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


async def file_complaint(client: AsyncClient, user: User, **overrides: str) -> dict[str, object]:
    response = await client.post(
        "/api/v1/grievances", json={**BODY, **overrides}, headers=bearer(user)
    )
    assert response.status_code == 201, response.text
    return response.json()


async def submitted_status(session: AsyncSession) -> GrievanceStatus:
    result = await session.execute(
        select(GrievanceStatus).where(GrievanceStatus.code == "submitted")
    )
    return result.scalar_one()


# --- POST /grievances -------------------------------------------------------


async def test_create_returns_the_new_complaint(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    citizen = await make_user(db_session)

    response = await client.post("/api/v1/grievances", json=BODY, headers=bearer(citizen))

    assert response.status_code == 201
    body = response.json()
    assert body["title"] == BODY["title"]
    assert body["description"] == BODY["description"]
    # The reporter is the caller, not anything the client sent.
    assert body["reporter_id"] == str(citizen.id)
    # Every new complaint starts at the same place, with the label resolved
    # through the relationship rather than hard-coded in Python.
    assert body["status"] == "submitted"
    assert body["status_label"] == "Submitted"
    # Triage assigns these later.
    assert body["department_id"] is None
    assert body["assigned_officer_id"] is None


@pytest.mark.parametrize(
    "extra",
    [
        {"reporter_id": "00000000-0000-4000-8000-000000000001"},
        {"status": "resolved"},
        {"status_id": "00000000-0000-4000-8000-000000000005"},
    ],
)
async def test_create_rejects_fields_the_client_may_not_set(
    client: AsyncClient, db_session: AsyncSession, extra: dict[str, str]
) -> None:
    """Unknown fields are a 422, not silently ignored.

    Filing a complaint as somebody else, or as already resolved, must not be a
    matter of adding a key to the JSON body.
    """
    citizen = await make_user(db_session)

    response = await client.post(
        "/api/v1/grievances", json={**BODY, **extra}, headers=bearer(citizen)
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


@pytest.mark.parametrize(
    "changes",
    [
        {"title": "ab"},
        {"title": "   "},
        {"description": "too short"},
        {"title": "x" * 201},
    ],
)
async def test_create_validates_title_and_description(
    client: AsyncClient, db_session: AsyncSession, changes: dict[str, str]
) -> None:
    citizen = await make_user(db_session)

    response = await client.post(
        "/api/v1/grievances", json={**BODY, **changes}, headers=bearer(citizen)
    )

    assert response.status_code == 422


async def test_create_requires_a_token(client: AsyncClient) -> None:
    response = await client.post("/api/v1/grievances", json=BODY)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "not_authenticated"


async def test_an_officer_may_also_file_a_complaint(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """An officer is a resident too, so filing is not restricted to citizens."""
    officer = await make_user(db_session, email="officer@city.gov", role=UserRole.OFFICER)

    response = await client.post("/api/v1/grievances", json=BODY, headers=bearer(officer))

    assert response.status_code == 201


# --- GET /grievances --------------------------------------------------------


async def test_list_returns_only_the_callers_complaints(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    asha = await make_user(db_session)
    ravi = await make_user(db_session, email="ravi@example.com")

    mine = await file_complaint(client, asha, title="My streetlight")
    await file_complaint(client, ravi, title="Ravi's drain")

    response = await client.get("/api/v1/grievances", headers=bearer(asha))

    assert response.status_code == 200
    body = response.json()
    assert [item["id"] for item in body["items"]] == [mine["id"]]
    assert body["limit"] == 20
    assert body["offset"] == 0


async def test_list_is_newest_first(client: AsyncClient, db_session: AsyncSession) -> None:
    citizen = await make_user(db_session)
    status = await submitted_status(db_session)

    # ``created_at`` is set explicitly: the mixin uses ``now()``, which in one
    # Postgres transaction is the transaction's start time for every row, so two
    # rows inserted in a test share a timestamp and would only be ordered by id.
    older = Grievance(
        title="Older complaint",
        description="Filed first, so it must appear last.",
        reporter_id=citizen.id,
        status=status,
        created_at=datetime(2026, 1, 1, 9, 0, tzinfo=UTC),
    )
    newer = Grievance(
        title="Newer complaint",
        description="Filed second, so it must appear first.",
        reporter_id=citizen.id,
        status=status,
        created_at=datetime(2026, 1, 2, 9, 0, tzinfo=UTC),
    )
    db_session.add_all([older, newer])
    await db_session.flush()

    response = await client.get("/api/v1/grievances", headers=bearer(citizen))

    assert [item["id"] for item in response.json()["items"]] == [str(newer.id), str(older.id)]


async def test_pagination_does_not_repeat_rows_with_equal_timestamps(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """The id tiebreaker is what keeps paging stable.

    Three rows with the same ``created_at`` are paged one at a time. Without a
    second sort key Postgres may return them in a different order per query, and
    a client would see one twice and miss another.
    """
    citizen = await make_user(db_session)
    status = await submitted_status(db_session)
    moment = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)

    for index in range(3):
        db_session.add(
            Grievance(
                title=f"Complaint {index}",
                description="Same timestamp as its neighbours.",
                reporter_id=citizen.id,
                status=status,
                created_at=moment,
            )
        )
    await db_session.flush()

    seen: list[str] = []
    for offset in range(3):
        response = await client.get(
            "/api/v1/grievances",
            params={"limit": 1, "offset": offset},
            headers=bearer(citizen),
        )
        assert response.status_code == 200
        seen.extend(item["id"] for item in response.json()["items"])

    assert len(seen) == 3
    assert len(set(seen)) == 3


async def test_list_echoes_the_paging_it_applied(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    citizen = await make_user(db_session)
    for index in range(3):
        await file_complaint(client, citizen, title=f"Complaint number {index}")

    first = await client.get(
        "/api/v1/grievances", params={"limit": 2, "offset": 0}, headers=bearer(citizen)
    )
    second = await client.get(
        "/api/v1/grievances", params={"limit": 2, "offset": 2}, headers=bearer(citizen)
    )

    assert len(first.json()["items"]) == 2
    assert first.json()["limit"] == 2
    assert second.json()["offset"] == 2
    assert len(second.json()["items"]) == 1
    # Two pages, no overlap.
    first_ids = {item["id"] for item in first.json()["items"]}
    second_ids = {item["id"] for item in second.json()["items"]}
    assert first_ids.isdisjoint(second_ids)


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 101}, {"offset": -1}])
async def test_paging_parameters_are_bounded(
    client: AsyncClient, db_session: AsyncSession, params: dict[str, int]
) -> None:
    citizen = await make_user(db_session)

    response = await client.get("/api/v1/grievances", params=params, headers=bearer(citizen))

    assert response.status_code == 422


async def test_list_requires_a_token(client: AsyncClient) -> None:
    response = await client.get("/api/v1/grievances")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "not_authenticated"


# --- PATCH /grievances/{id}/status -----------------------------------------


async def test_officer_changes_the_status_of_any_complaint(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    citizen = await make_user(db_session)
    officer = await make_user(db_session, email="officer@city.gov", role=UserRole.OFFICER)
    complaint = await file_complaint(client, citizen)

    response = await client.patch(
        f"/api/v1/grievances/{complaint['id']}/status",
        json={"status": "under_review"},
        headers=bearer(officer),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "under_review"
    assert body["status_label"] == "Under review"
    # The officer changed one thing, not the complaint itself.
    assert body["title"] == complaint["title"]
    assert body["description"] == complaint["description"]
    assert body["reporter_id"] == complaint["reporter_id"]


async def test_admin_may_also_change_the_status(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    citizen = await make_user(db_session)
    admin = await make_user(db_session, email="admin@city.gov", role=UserRole.ADMIN)
    complaint = await file_complaint(client, citizen)

    response = await client.patch(
        f"/api/v1/grievances/{complaint['id']}/status",
        json={"status": "resolved"},
        headers=bearer(admin),
    )

    assert response.status_code == 200
    assert response.json()["status"] == "resolved"


async def test_the_reporter_cannot_change_the_status(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """A citizen can file and read, but the workflow belongs to staff."""
    citizen = await make_user(db_session)
    complaint = await file_complaint(client, citizen)

    response = await client.patch(
        f"/api/v1/grievances/{complaint['id']}/status",
        json={"status": "resolved"},
        headers=bearer(citizen),
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "permission_denied"

    # The refused request changed nothing.
    listed = await client.get("/api/v1/grievances", headers=bearer(citizen))
    assert listed.json()["items"][0]["status"] == "submitted"


async def test_the_status_route_checks_the_token_before_the_role(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    citizen = await make_user(db_session)
    complaint = await file_complaint(client, citizen)

    response = await client.patch(
        f"/api/v1/grievances/{complaint['id']}/status", json={"status": "resolved"}
    )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "not_authenticated"


async def test_unknown_complaint_returns_404(client: AsyncClient, db_session: AsyncSession) -> None:
    officer = await make_user(db_session, email="officer@city.gov", role=UserRole.OFFICER)

    response = await client.patch(
        "/api/v1/grievances/00000000-0000-4000-8000-0000000000ff/status",
        json={"status": "resolved"},
        headers=bearer(officer),
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


async def test_unknown_status_code_returns_400_with_the_valid_ones(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """The valid codes are rows, so this is a lookup failure: 400, not 422."""
    citizen = await make_user(db_session)
    officer = await make_user(db_session, email="officer@city.gov", role=UserRole.OFFICER)
    complaint = await file_complaint(client, citizen)

    response = await client.patch(
        f"/api/v1/grievances/{complaint['id']}/status",
        json={"status": "banana"},
        headers=bearer(officer),
    )

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "invalid_status"
    assert "submitted" in error["message"]


async def test_setting_the_current_status_again_is_a_no_op(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """A retried request, or two officers agreeing, must not fail."""
    citizen = await make_user(db_session)
    officer = await make_user(db_session, email="officer@city.gov", role=UserRole.OFFICER)
    complaint = await file_complaint(client, citizen)

    response = await client.patch(
        f"/api/v1/grievances/{complaint['id']}/status",
        json={"status": "submitted"},
        headers=bearer(officer),
    )

    assert response.status_code == 200
    assert response.json()["status"] == "submitted"
    # No UPDATE was issued, so the row's timestamp did not move.
    assert response.json()["updated_at"] == complaint["updated_at"]


async def test_status_update_rejects_extra_fields(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """The status route cannot be used to edit the citizen's text."""
    citizen = await make_user(db_session)
    officer = await make_user(db_session, email="officer@city.gov", role=UserRole.OFFICER)
    complaint = await file_complaint(client, citizen)

    response = await client.patch(
        f"/api/v1/grievances/{complaint['id']}/status",
        json={"status": "resolved", "title": "Something else"},
        headers=bearer(officer),
    )

    assert response.status_code == 422


async def test_grievance_routes_are_documented_in_openapi(client: AsyncClient) -> None:
    paths = (await client.get("/openapi.json")).json()["paths"]

    assert "post" in paths["/api/v1/grievances"]
    assert "get" in paths["/api/v1/grievances"]
    patch = paths["/api/v1/grievances/{grievance_id}/status"]["patch"]
    assert "403" in patch["responses"]
    assert "404" in patch["responses"]
