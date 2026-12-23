"""Tenant A tries to reach tenant B through every route, job, cache key and log line."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid

import fakeredis
import jwt
import psycopg2
import pytest

from api.tests.conftest import (
    JWT_ALGORITHM,
    JWT_SECRET,
    _make_token,
    make_admin_token,
    seed_account,
)
from pipelines.transforms.fatigue import run_fatigue
from pipelines.transforms.nba import run_nba
from storage.tenancy import TenantDatabase, create_pool

MARKER = "bravo-only"
DOMAIN = f"{MARKER}.com"

# These have no tenant token: health, sign-in, signed requests and provisioning.
# test_integrations.py checks which tenant a signed request reaches
PUBLIC = {
    ("get", "/health"),
    ("post", "/v1/auth/token"),
    ("post", "/v1/auth/password"),
    ("post", "/v1/integrations/hubspot/webhooks"),
    ("get", "/v1/integrations/hubspot/card"),
    ("post", "/v1/integrations/slack/interactions"),
    ("post", "/v1/tenants"),
}


def _routes(app) -> list[tuple[str, str]]:
    paths = app.openapi()["paths"]
    return sorted((m, p) for p, methods in paths.items() for m in methods)


@pytest.fixture
def two_tenants(postgres_url, make_tenant):
    a, b = make_tenant("alpha"), make_tenant("bravo")
    seed_account(postgres_url, a.schema_name, "alpha.com")
    seed_account(postgres_url, b.schema_name, DOMAIN)
    ids = {}
    conn = psycopg2.connect(postgres_url)
    with conn, conn.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO public.webhook_registrations (tenant_id, target_url, event_types, secret)
            VALUES (%s, %s, ARRAY['nba.created']::webhook_event_type[], 's') RETURNING id
            """,
            (b.id, f"https://{DOMAIN}/hook"),
        )
        ids["webhook_id"] = str(cursor.fetchone()[0])
        cursor.execute(
            """
            INSERT INTO public.users (tenant_id, email, name, role, password_hash)
            VALUES (%s, %s, %s, 'admin', 'x') RETURNING id
            """,
            (b.id, f"{uuid.uuid4().hex}@{DOMAIN}", MARKER),
        )
        ids["user_id"] = str(cursor.fetchone()[0])
        cursor.execute(f"SELECT id FROM {b.schema_name}.next_best_actions LIMIT 1")
        ids["action_id"] = str(cursor.fetchone()[0])
        cursor.execute(
            f"INSERT INTO {b.schema_name}.governor_senders (name, kind, channels, purposes, "
            "created_by) VALUES (%s, 'AGENT', '{EMAIL}', '{DEAL}', 'x') RETURNING id",
            (MARKER,),
        )
        ids["sender_id"] = str(cursor.fetchone()[0])
        cursor.execute(
            f"""
            WITH d AS (
                INSERT INTO {b.schema_name}.governor_decisions (operation, actor, account_id,
                    account_domain, channel, purpose, units, rule_id, evaluated, decision, reason,
                    mode, playbook_version, usage, created_at)
                SELECT 'RESERVE', 'x', id, domain, 'EMAIL', 'DEAL', 1, 'within_limits', 'ALLOW',
                       'ALLOW', 'x', 'observe', 0, '{{}}', NOW()
                FROM {b.schema_name}.accounts LIMIT 1 RETURNING id, account_id)
            INSERT INTO {b.schema_name}.governor_reservations (id, account_id, channel, units,
                                                               state, created_at, expires_at)
            SELECT id, account_id, 'EMAIL', 1, 'RESERVED', NOW(), NOW() + INTERVAL '1 hour' FROM d
            RETURNING id
            """
        )
        ids["reservation_id"] = str(cursor.fetchone()[0])
        cursor.execute(
            f"INSERT INTO {b.schema_name}.agent_runs (workflow, account_id, version, state, "
            "requested_by, output, expires_at) SELECT 'ACCOUNT_BRIEF', id, 'x', 'completed', %s, "
            f"'{{}}', NOW() FROM {b.schema_name}.accounts LIMIT 1 RETURNING id",
            (MARKER,),
        )
        ids["run_id"] = str(cursor.fetchone()[0])
        cursor.execute(
            f"INSERT INTO {b.schema_name}.agent_proposals (run_id, kind, content, content_hash, "
            "expires_at) VALUES (%s, 'CRM_TASK', %s, 'x', NOW() + INTERVAL '1 day') RETURNING id",
            (ids["run_id"], json.dumps({"title": MARKER, "items": [MARKER]})),
        )
        ids["proposal_id"] = str(cursor.fetchone()[0])
        cursor.execute(
            f"INSERT INTO {b.schema_name}.approved_content (title, body, created_by) "
            "VALUES (%s, %s, 'x') RETURNING id",
            (MARKER, MARKER),
        )
        ids["content_id"] = str(cursor.fetchone()[0])
        cursor.execute(
            f"INSERT INTO {b.schema_name}.tenant_playbooks (version, settings, note, created_by) "
            "VALUES (1, '{}', %s, 'x')",
            (MARKER,),
        )
        cursor.execute(
            """
            INSERT INTO public.crm_connections (tenant_id, provider, external_id, access_token,
                                                refresh_token, token_expires_at)
            VALUES (%s, 'HUBSPOT', %s, 'x', 'x', NOW())
            """,
            (b.id, f"{MARKER}-{uuid.uuid4().hex[:6]}"),
        )
    conn.close()
    return a, b, ids


def _snapshot(url: str, schema: str, tenant_id: str) -> dict[str, str]:
    """A checksum of everything that belongs to a tenant."""
    conn = psycopg2.connect(url)
    result = {}
    with conn, conn.cursor() as cursor:
        cursor.execute("SELECT tablename FROM pg_tables WHERE schemaname = %s", (schema,))
        queries = {t: f'SELECT * FROM "{schema}"."{t}"' for (t,) in cursor.fetchall()}
        for table in (
            "users",
            "webhook_registrations",
            "crm_connections",
            "webhook_delivery_log",
            "slack_connections",
            "oauth_grants",
            "access_reviews",
        ):
            queries[f"public.{table}"] = (
                f"SELECT * FROM public.{table} WHERE tenant_id = '{tenant_id}'"
            )
        for name, query in queries.items():
            cursor.execute(
                f"SELECT md5(COALESCE(string_agg(r::text, '|' ORDER BY r::text), '')) "
                f"FROM ({query}) r"
            )
            result[name] = cursor.fetchone()[0]
    conn.close()
    return result


def test_every_route(app, real_client, two_tenants, postgres_url, caplog):
    a, b, ids = two_tenants
    token = make_admin_token(postgres_url, a.id)  # systems cannot use the user routes
    headers = {"Authorization": f"Bearer {token}"}
    assert real_client.get("/v1/users/me", headers=headers).json()["role"] == "admin"
    before = _snapshot(postgres_url, b.schema_name, b.id)
    contact = {"account": DOMAIN, "channel": "EMAIL", "purpose": "DEAL"}
    bodies = {
        "signals": {
            "member_email": f"cfo@{DOMAIN}",
            "signal_type": "email_open",
            "channel": "email",
            "occurred_at": "2026-01-01T00:00:00Z",
        },
        "webhooks": {"target_url": "https://alpha.com/h", "event_types": ["nba.created"]},
        "users": {"email": f"{uuid.uuid4().hex}@alpha.com", "name": "New", "role": "viewer"},
        "{user_id}": {"role": "viewer"},
        "events": {"event_type": "ACCEPTED"},
        "check": contact,
        "reservations": {**contact, "idempotency_key": "k"},
        "overrides": {**contact, "reason": "WRONG_DATA"},
        "mode": {"mode": "enforce"},
        "senders": {"name": "a", "kind": "AGENT", "channels": ["EMAIL"], "purposes": ["DEAL"]},
        "{sender_id}": {"is_active": False},
        "comparison": {"name": "Pilot"},
        "reviews": {"people": []},
        "experiments": {"name": "Wait", "rule_action": "RE_ENGAGE", "alternative": "NURTURE"},
        "settings": {"summary_user_ids": [ids["user_id"]]},
        "authorization": {"request": "x", "approve": True},
        "/v1/agents/settings": {"is_enabled": True, "monthly_budget_usd": 1},
        "feedback": {"is_useful": True},
        "conclusion": {"decision": "CONTINUE", "cause": "OTHER"},
        "content": {"title": "Security", "body": "Data is encrypted in transit and at rest."},
        "{proposal_id}": {"content_hash": "0" * 64, "changes": {"title": "x"}},
        "approve": {"content_hash": "0" * 64},
        "what-if": {"contacts": [{"at": "2099-01-01T00:00:00Z"}]},
        "reject": {"content_hash": "0" * 64, "reason": "DISAGREE"},
    }
    values = {
        **ids,
        "domain": DOMAIN,
        "month": "2026-12",
        "figure": "contacts",
        "workflow": "deal-review",
    }
    reached = []
    with caplog.at_level(logging.INFO):
        for method, template in _routes(app):
            if (method, template) in PUBLIC:
                continue
            path = re.sub(r"\{(\w+)\}", lambda m: values[m.group(1)], template)
            body = bodies.get(template) or bodies.get(template.rsplit("/", 1)[-1])
            body = body if method != "get" else None
            response = real_client.request(method, path, json=body, headers=headers)
            reached.append(template)
            assert response.status_code != 500, (method, template)
            names_b = "{" in template and "{month}" not in template
            if names_b and not template.endswith("/signals"):
                # Something of B, named by A, does not exist
                assert response.status_code in (404, 422), (method, template)
            # A domain in the request can be repeated in the answer
            repeats = "{" in template or (body or {}).get("account") == DOMAIN
            content = response.text.replace(DOMAIN, "") if repeats else response.text
            assert MARKER not in content, (method, template)
            # Without a token, nothing is available
            assert real_client.request(method, path, json=body).status_code in (401, 403), template
    assert len(reached) >= 20
    assert _snapshot(postgres_url, b.schema_name, b.id) == before

    # No log line about these requests mentions the other tenant
    assert b.id not in caplog.text
    assert b.schema_name not in caplog.text


async def test_jobs_and_cache(postgres_url, two_tenants):
    a, b, _ = two_tenants
    before = await asyncio.to_thread(_snapshot, postgres_url, b.schema_name, b.id)
    cache = fakeredis.FakeRedis(decode_responses=True)
    pool = await create_pool(postgres_url, min_size=0, max_size=2)
    try:
        await run_fatigue(TenantDatabase(pool, a), cache)
        await run_nba(TenantDatabase(pool, a), cache)
    finally:
        await pool.close()
    assert await asyncio.to_thread(_snapshot, postgres_url, b.schema_name, b.id) == before
    assert all(key.startswith(f"{a.schema_name}:") for key in cache.scan_iter("*"))


def test_person_cannot_use_another_tenants_id(real_client, two_tenants, postgres_url):
    a, b, _ = two_tenants
    genuine = make_admin_token(postgres_url, a.id)
    claims = jwt.decode(genuine, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    forged = {**claims, "sub": b.id}
    token = jwt.encode(forged, JWT_SECRET, algorithm=JWT_ALGORITHM)
    response = real_client.get("/v1/accounts", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


def test_access_log_names_the_tenant(real_client, two_tenants, caplog):
    a, _, _ = two_tenants
    headers = {"Authorization": f"Bearer {_make_token(tenant_id=a.id)}"}
    with caplog.at_level(logging.INFO, logger="harmoni.access"):
        real_client.get("/v1/accounts", headers=headers)
    assert f'"tenant_id": "{a.id}"' in caplog.text
