"""API tests for the login rate limit.

These use the real limits (5 per account, 15 minutes) because the wiring is what
is under test here: the router has to pass the client address, and the counters
have to survive the 401 they are recorded alongside.
"""

from __future__ import annotations

from httpx import AsyncClient, Response

EMAIL = "asha@example.com"
PASSWORD = "correct-horse-battery"
WRONG = "definitely-not-the-password"


async def register(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": EMAIL, "full_name": "Asha Rao", "password": PASSWORD},
    )
    assert response.status_code == 201


async def attempt(client: AsyncClient, *, username: str = EMAIL, password: str = WRONG) -> Response:
    return await client.post(
        "/api/v1/auth/login", data={"username": username, "password": password}
    )


async def test_the_sixth_wrong_password_returns_429(client: AsyncClient) -> None:
    await register(client)

    for _ in range(5):
        assert (await attempt(client)).status_code == 401

    blocked = await attempt(client)

    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "rate_limited"
    assert 1 <= int(blocked.headers["retry-after"]) <= 900


async def test_the_block_applies_before_the_password_is_checked(client: AsyncClient) -> None:
    """That ordering is what makes the limit cheaper than the attack."""
    await register(client)
    for _ in range(5):
        await attempt(client)

    # The right password now gets the same 429 as the wrong one.
    response = await attempt(client, password=PASSWORD)

    assert response.status_code == 429


async def test_a_successful_login_clears_the_failures(client: AsyncClient) -> None:
    await register(client)
    for _ in range(4):
        assert (await attempt(client)).status_code == 401

    assert (await attempt(client, password=PASSWORD)).status_code == 200

    # Four more failures would cross the limit if the counter had survived.
    for _ in range(4):
        assert (await attempt(client)).status_code == 401


async def test_unknown_email_is_limited_exactly_like_a_real_one(client: AsyncClient) -> None:
    """Otherwise 429 becomes a way to learn which addresses have accounts."""
    await register(client)
    for _ in range(5):
        await attempt(client)
    for _ in range(5):
        await attempt(client, username="nobody@example.com")

    known = await attempt(client)
    unknown = await attempt(client, username="nobody@example.com")

    assert known.status_code == unknown.status_code == 429
    assert known.json() == unknown.json()
    # Retry-After is the time left in each block, so the two differ by however
    # long the test took between them. Anything close is fine; the value says
    # nothing about whether the account exists.
    assert abs(int(known.headers["retry-after"]) - int(unknown.headers["retry-after"])) <= 5


async def test_another_account_is_not_blocked_by_someone_elses_attempts(
    client: AsyncClient,
) -> None:
    await register(client)
    for _ in range(5):
        await attempt(client)

    response = await attempt(client, username="ravi@example.com")

    # Still a 401 for the non-existent address: it has its own budget.
    assert response.status_code == 401


async def test_429_is_documented_in_openapi(client: AsyncClient) -> None:
    operation = (await client.get("/openapi.json")).json()["paths"]["/api/v1/auth/login"]["post"]

    assert "429" in operation["responses"]
