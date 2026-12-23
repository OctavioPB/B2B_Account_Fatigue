"""Sign-in, roles and access changes."""

from __future__ import annotations

import time
import uuid

import pytest

from api.tests.conftest import _make_token
from storage.users import UserRepository

PASSWORD = "correct horse battery"  # noqa: S105 - test value


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def email() -> str:
    return f"{uuid.uuid4().hex[:10]}@example.com"


@pytest.fixture
def person(client, email):
    """A person with the admin role and a password."""

    def _make(role: str = "admin", address: str = email) -> dict:
        body = {"email": address, "name": "Ana", "role": role}
        invited = client.post("/v1/users", json=body)
        assert invited.status_code == 201, invited.text
        reset = {"token": invited.json()["invite_token"], "password": PASSWORD}
        assert client.post("/v1/auth/password", json=reset).status_code == 204
        return invited.json()

    return _make


def _login(client, address: str, password: str = PASSWORD):
    return client.post("/v1/auth/token", json={"email": address, "password": password})


class TestSignIn:
    def test_invitation_password_and_token(self, client, person, email):
        user = person("seller")
        signed_in = _login(client, email.upper())
        assert signed_in.status_code == 200
        assert signed_in.json()["role"] == "seller"
        client.app.dependency_overrides.clear()
        me = client.get("/v1/users/me", headers=_auth(signed_in.json()["access_token"]))
        assert (me.json()["user_id"], me.json()["name"]) == (user["id"], "Ana")

    def test_invitation_works_once(self, client, person, email):
        token = person()["invite_token"]
        again = client.post("/v1/auth/password", json={"token": token, "password": PASSWORD})
        assert again.status_code == 400

    def test_short_password_is_refused(self, client):
        body = {"token": "x" * 43, "password": "short"}
        assert client.post("/v1/auth/password", json=body).status_code == 422

    def test_wrong_and_unknown_give_the_same_answer(self, client, person, email):
        person()
        wrong = _login(client, email, "wrong")
        unknown = _login(client, "nobody@example.com")
        assert wrong.status_code == unknown.status_code == 401
        assert wrong.json() == unknown.json()

    def test_repeated_failures_lock_the_account(self, client, person, email):
        person()
        for _ in range(5):
            assert _login(client, email, "wrong").status_code == 401
        assert _login(client, email).status_code == 401  # locked, even with the right password

    def test_success_resets_the_failures(self, client, person, email):
        person()
        for _ in range(2):
            for _ in range(3):
                _login(client, email, "wrong")
            assert _login(client, email).status_code == 200


class TestAccess:
    def test_removed_access_ends_at_once(self, client, person, email, mock_tenant):
        user = person("seller")
        token = _login(client, email).json()["access_token"]
        overrides = dict(client.app.dependency_overrides)
        removed = client.patch(f"/v1/users/{user['id']}", json={"is_active": False})
        assert removed.json()["is_active"] is False
        client.app.dependency_overrides.clear()
        assert client.get("/v1/users/me", headers=_auth(token)).status_code == 401
        client.app.dependency_overrides.update(overrides)
        assert _login(client, email).status_code == 401

    def test_email_belongs_to_one_workspace(self, client, person, email):
        person()
        again = client.post("/v1/users", json={"email": email, "name": "B", "role": "viewer"})
        assert again.status_code == 409

    async def test_last_administrator_stays(self, pg_pool, make_tenant):
        from storage.users import LastAdminError

        tenant, users = make_tenant("adm"), UserRepository(pg_pool)
        first, _ = await users.create(tenant.id, f"{tenant.slug}-1@example.com", "A", "admin")
        with pytest.raises(LastAdminError):
            await users.update(tenant.id, first.id, "viewer", None)
        await users.create(tenant.id, f"{tenant.slug}-2@example.com", "B", "admin")
        changed = await users.update(tenant.id, first.id, "viewer", None)
        assert changed is not None
        assert changed.role == "viewer"


_WEBHOOK = {"target_url": "https://example.com/hook", "event_types": ["nba.created"]}


@pytest.mark.parametrize(
    ("role", "method", "path", "body", "allowed"),
    [
        ("viewer", "GET", "/v1/accounts", None, True),
        ("viewer", "POST", "/v1/accounts/acme.com/signals", {}, False),
        ("seller", "POST", "/v1/webhooks", _WEBHOOK, False),
        ("revops", "POST", "/v1/webhooks", _WEBHOOK, True),
        ("seller", "PUT", "/v1/playbook", {}, False),
        ("revops", "GET", "/v1/users", None, False),
        ("revops", "DELETE", "/v1/connections/hubspot", None, False),
        ("admin", "GET", "/v1/users", None, False),  # a system can never be an administrator
        ("made-up", "GET", "/v1/accounts", None, True),
        ("made-up", "POST", "/v1/webhooks", _WEBHOOK, False),
    ],
)
def test_system_roles(real_client, role, method, path, body, allowed):
    headers = _auth(_make_token(role=role))
    status = real_client.request(method, path, json=body, headers=headers).status_code
    assert (status != 403) is allowed


def test_audit_names_the_person(client, person, email, postgres_url):
    import psycopg2

    user = person("revops")
    token = _login(client, email).json()["access_token"]
    client.app.dependency_overrides.pop(
        next(k for k in client.app.dependency_overrides if k.__name__ == "get_current_tenant")
    )
    created = client.post("/v1/webhooks", json=_WEBHOOK, headers=_auth(token))
    assert created.status_code == 201
    conn = psycopg2.connect(postgres_url)
    deadline = time.monotonic() + 5
    paths: list = []
    while "/v1/webhooks" not in paths and time.monotonic() < deadline:
        with conn, conn.cursor() as cursor:
            cursor.execute("SELECT path FROM audit_log WHERE user_id = %s", (user["id"],))
            paths = [row[0] for row in cursor.fetchall()]
        time.sleep(0.05)
    conn.close()
    assert "/v1/webhooks" in paths
