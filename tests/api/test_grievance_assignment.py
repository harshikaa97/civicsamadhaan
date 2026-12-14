"""API tests for assigning a complaint to a department and an officer.

The rules worth testing at the HTTP layer: only staff may assign, the department
must be active, the assignee must be somebody who can actually act on a complaint,
and an assignment is not a status change (so the status and its history stay put).
"""

from __future__ import annotations

import uuid

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_access_token, hash_password
from app.modules.departments.models import Department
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
    is_active: bool = True,
) -> User:
    """Insert a user directly: registration can only create citizens."""
    user = await UserRepository(session).create(
        email=email,
        full_name="Asha Rao",
        hashed_password=hash_password(PASSWORD),
        role=role,
    )
    user.is_active = is_active
    await session.flush()
    return user


async def make_department(
    session: AsyncSession,
    *,
    code: str = "pwd",
    name: str = "Public Works Department",
    is_active: bool = True,
) -> Department:
    department = Department(name=name, code=code, is_active=is_active)
    session.add(department)
    await session.flush()
    return department


def bearer(user: User) -> dict[str, str]:
    token = create_access_token(subject=str(user.id), role=user.role.value)
    return {"Authorization": f"Bearer {token}"}


async def file_complaint(client: AsyncClient, user: User) -> dict[str, object]:
    response = await client.post("/api/v1/grievances", json=BODY, headers=bearer(user))
    assert response.status_code == 201, response.text
    return response.json()


async def assign(
    client: AsyncClient,
    user: User,
    grievance_id: object,
    *,
    department_id: object = None,
    assigned_officer_id: object = None,
) -> object:
    return await client.patch(
        f"/api/v1/grievances/{grievance_id}/assignment",
        json={"department_id": department_id, "assigned_officer_id": assigned_officer_id},
        headers=bearer(user),
    )


# --- the happy path ---------------------------------------------------------


async def test_officer_assigns_a_department_and_an_officer(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    citizen = await make_user(db_session, email="asha@example.com")
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)
    department = await make_department(db_session)
    complaint = await file_complaint(client, citizen)

    response = await assign(
        client,
        officer,
        complaint["id"],
        department_id=str(department.id),
        assigned_officer_id=str(officer.id),
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["department_id"] == str(department.id)
    assert body["assigned_officer_id"] == str(officer.id)
    # An assignment is not a status change.
    assert body["status"] == "submitted"
    assert body["title"] == complaint["title"]


async def test_assignment_writes_no_history_entry(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """The trail records status decisions, and this is not one."""
    citizen = await make_user(db_session, email="asha@example.com")
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)
    department = await make_department(db_session)
    complaint = await file_complaint(client, citizen)

    await assign(
        client,
        officer,
        complaint["id"],
        department_id=str(department.id),
        assigned_officer_id=str(officer.id),
    )

    history = await client.get(
        f"/api/v1/grievances/{complaint['id']}/history", headers=bearer(citizen)
    )
    assert len(history.json()["items"]) == 1


async def test_assignment_can_be_cleared(client: AsyncClient, db_session: AsyncSession) -> None:
    """A body with both values null takes the complaint off somebody's desk."""
    citizen = await make_user(db_session, email="asha@example.com")
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)
    department = await make_department(db_session)
    complaint = await file_complaint(client, citizen)
    await assign(
        client,
        officer,
        complaint["id"],
        department_id=str(department.id),
        assigned_officer_id=str(officer.id),
    )

    response = await assign(client, officer, complaint["id"])

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["department_id"] is None
    assert body["assigned_officer_id"] is None


async def test_repeating_the_same_assignment_changes_nothing(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """A retried request must not touch ``updated_at`` or the row."""
    citizen = await make_user(db_session, email="asha@example.com")
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)
    department = await make_department(db_session)
    complaint = await file_complaint(client, citizen)

    first = await assign(
        client,
        officer,
        complaint["id"],
        department_id=str(department.id),
        assigned_officer_id=str(officer.id),
    )
    second = await assign(
        client,
        officer,
        complaint["id"],
        department_id=str(department.id),
        assigned_officer_id=str(officer.id),
    )

    assert first.status_code == second.status_code == 200
    assert first.json()["updated_at"] == second.json()["updated_at"]


async def test_a_department_can_be_set_without_an_officer(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Routing and staffing are separate decisions."""
    citizen = await make_user(db_session, email="asha@example.com")
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)
    department = await make_department(db_session)
    complaint = await file_complaint(client, citizen)

    response = await assign(client, officer, complaint["id"], department_id=str(department.id))

    assert response.status_code == 200, response.text
    assert response.json()["department_id"] == str(department.id)
    assert response.json()["assigned_officer_id"] is None


# --- refused values ---------------------------------------------------------


async def test_unknown_department_is_refused(client: AsyncClient, db_session: AsyncSession) -> None:
    citizen = await make_user(db_session, email="asha@example.com")
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)
    complaint = await file_complaint(client, citizen)

    response = await assign(client, officer, complaint["id"], department_id=str(uuid.uuid4()))

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_department"
    listed = await client.get("/api/v1/grievances", headers=bearer(citizen))
    assert listed.json()["items"][0]["department_id"] is None


async def test_inactive_department_is_refused(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Retired departments keep old work but take no new work."""
    citizen = await make_user(db_session, email="asha@example.com")
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)
    department = await make_department(db_session, is_active=False)
    complaint = await file_complaint(client, citizen)

    response = await assign(client, officer, complaint["id"], department_id=str(department.id))

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_department"


async def test_a_citizen_cannot_be_the_assignee(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Work assigned to a citizen would be work nobody can see."""
    reporter = await make_user(db_session, email="asha@example.com")
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)
    other_citizen = await make_user(db_session, email="ravi@example.com")
    complaint = await file_complaint(client, reporter)

    response = await assign(
        client, officer, complaint["id"], assigned_officer_id=str(other_citizen.id)
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_assignee"


async def test_an_inactive_officer_cannot_be_the_assignee(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    citizen = await make_user(db_session, email="asha@example.com")
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)
    retired = await make_user(
        db_session, email="retired@city.gov", role=UserRole.OFFICER, is_active=False
    )
    complaint = await file_complaint(client, citizen)

    response = await assign(client, officer, complaint["id"], assigned_officer_id=str(retired.id))

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_assignee"


async def test_an_admin_may_be_the_assignee(client: AsyncClient, db_session: AsyncSession) -> None:
    """An admin can also work a complaint, so the check admits the role."""
    citizen = await make_user(db_session, email="asha@example.com")
    admin = await make_user(db_session, email="admin@city.gov", role=UserRole.ADMIN)
    complaint = await file_complaint(client, citizen)

    response = await assign(client, admin, complaint["id"], assigned_officer_id=str(admin.id))

    assert response.status_code == 200, response.text
    assert response.json()["assigned_officer_id"] == str(admin.id)


# --- who may call it --------------------------------------------------------


async def test_a_citizen_cannot_assign(client: AsyncClient, db_session: AsyncSession) -> None:
    citizen = await make_user(db_session, email="asha@example.com")
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)
    complaint = await file_complaint(client, citizen)

    response = await assign(client, citizen, complaint["id"], assigned_officer_id=str(officer.id))

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "permission_denied"
    listed = await client.get("/api/v1/grievances", headers=bearer(citizen))
    assert listed.json()["items"][0]["assigned_officer_id"] is None


async def test_assignment_requires_a_token(client: AsyncClient, db_session: AsyncSession) -> None:
    citizen = await make_user(db_session, email="asha@example.com")
    complaint = await file_complaint(client, citizen)

    response = await client.patch(
        f"/api/v1/grievances/{complaint['id']}/assignment",
        json={"department_id": None, "assigned_officer_id": None},
    )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "not_authenticated"


async def test_unknown_complaint_returns_404(client: AsyncClient, db_session: AsyncSession) -> None:
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)

    response = await assign(client, officer, str(uuid.uuid4()))

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


async def test_extra_body_fields_are_rejected(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """The officer assigns; they do not edit the citizen's words."""
    citizen = await make_user(db_session, email="asha@example.com")
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)
    complaint = await file_complaint(client, citizen)

    response = await client.patch(
        f"/api/v1/grievances/{complaint['id']}/assignment",
        json={
            "department_id": None,
            "assigned_officer_id": None,
            "title": "Something else",
        },
        headers=bearer(officer),
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


async def test_missing_body_key_is_rejected(client: AsyncClient, db_session: AsyncSession) -> None:
    """Both keys are required, so ``{}`` cannot silently unassign one of them."""
    citizen = await make_user(db_session, email="asha@example.com")
    officer = await make_user(db_session, email="meera@city.gov", role=UserRole.OFFICER)
    complaint = await file_complaint(client, citizen)

    response = await client.patch(
        f"/api/v1/grievances/{complaint['id']}/assignment",
        json={},
        headers=bearer(officer),
    )

    assert response.status_code == 422
