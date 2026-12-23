"""Audit log and rate limit with real tenants."""

from __future__ import annotations

import json
import time

import fakeredis
import psycopg2
import pytest
from fastapi.testclient import TestClient

from api import main
from api.config import get_settings
from api.tests.conftest import _make_token


@pytest.fixture
def limited_client(monkeypatch, test_settings, seeded_tenant):
    monkeypatch.setattr(
        main.aioredis,
        "from_url",
        lambda *_, **__: fakeredis.FakeAsyncRedis(decode_responses=True),
    )
    settings = test_settings.model_copy(update={"rate_limit_enabled": True})
    app = main.create_app(settings=settings)
    app.dependency_overrides[get_settings] = lambda: settings
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


def test_limit_comes_from_the_tenant_record(limited_client, postgres_url, make_tenant):
    tenant, neighbour = make_tenant(), make_tenant()
    conn = psycopg2.connect(postgres_url)
    with conn, conn.cursor() as cursor:
        cursor.execute("UPDATE public.tenants SET rate_limit_rpm = 10 WHERE id = %s", (tenant.id,))
    conn.close()
    # The token claims a higher limit, which is ignored
    headers = {"Authorization": f"Bearer {_make_token(tenant_id=tenant.id, rpm=9999)}"}
    codes = [limited_client.get("/v1/accounts", headers=headers).status_code for _ in range(25)]
    assert codes[:10] == [200] * 10
    assert 429 in codes
    other = {"Authorization": f"Bearer {_make_token(tenant_id=neighbour.id)}"}
    assert limited_client.get("/v1/accounts", headers=other).status_code == 200


def _audit_rows(url: str, path: str, tenant_id: str):
    conn = psycopg2.connect(url)
    try:
        with conn.cursor() as cursor:
            for _ in range(50):  # rows are written after the response
                cursor.execute(
                    "SELECT response_status, request_body, actor_jwt_sub FROM public.audit_log"
                    " WHERE path = %s AND tenant_id = %s",
                    (path, tenant_id),
                )
                if rows := cursor.fetchall():
                    return rows
                conn.rollback()
                time.sleep(0.05)
    finally:
        conn.close()
    return []


def test_write_is_audited_with_tenant_and_without_email(real_client, postgres_url, make_tenant):
    tenant = make_tenant()
    path = "/v1/accounts/audited.com/signals"
    r = real_client.post(
        path,
        headers={
            "Authorization": f"Bearer {_make_token(tenant_id=tenant.id)}",
            "X-Forwarded-For": "not-an-address",
        },
        json={
            "member_email": "alice@audited.com",
            "signal_type": "email_open",
            "channel": "email",
            "occurred_at": "2026-07-01T10:00:00Z",
        },
    )
    assert r.status_code == 202
    ((status, body, actor),) = _audit_rows(postgres_url, path, tenant.id)
    assert (status, actor) == (202, tenant.id)
    assert "alice" not in json.dumps(body)
