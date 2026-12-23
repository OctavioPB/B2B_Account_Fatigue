"""pytest fixtures for the harmoni API test suite.

The API runs against a real, migrated PostgreSQL (see the root conftest). Redis and
Kafka are replaced.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import jwt
import psycopg2
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

# api.main builds an app on import, which needs these settings to exist.
os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost:5432/harmoni_test")
os.environ.setdefault("API_SECRET_KEY", "test-jwt-secret-32-chars-minimum!")
os.environ.setdefault("HARMONI_ADMIN_TOKEN", "test-admin-secret")

from api.config import Settings, get_settings
from api.main import create_app
from api.middleware.auth import TenantContext, get_current_tenant, require_admin

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

MOCK_TENANT_ID = "11111111-1111-1111-1111-111111111111"
MOCK_TENANT_SLUG = "test-corp"
MOCK_SCHEMA = "tenant_test_corp"
MOCK_ADMIN_TOKEN = "test-admin-secret"
JWT_SECRET = "test-jwt-secret-32-chars-minimum!"
JWT_ALGORITHM = "HS256"


# ---------------------------------------------------------------------------
# Settings override
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def test_settings(postgres_url: str) -> Settings:
    return Settings(
        database_url=postgres_url,
        encryption_key=Fernet.generate_key().decode(),
        api_secret_key=JWT_SECRET,
        jwt_algorithm=JWT_ALGORITHM,
        harmoni_admin_token=MOCK_ADMIN_TOKEN,
        redis_url="redis://localhost:6379/15",
        rate_limit_enabled=False,
        feature_governor=True,
        feature_mcp_server=True,
        feature_agent_workflows=True,
        feature_recovery_model=True,
        feature_exploration=True,
        metrics_token="metrics-secret",
        log_json=False,
        log_level="WARNING",
    )


# ---------------------------------------------------------------------------
# JWT helpers
# ---------------------------------------------------------------------------


def _make_token(
    tenant_id: str = MOCK_TENANT_ID,
    slug: str = MOCK_TENANT_SLUG,
    schema: str = MOCK_SCHEMA,
    plan: str = "growth",
    rpm: int = 60,
    expired: bool = False,
    role: str = "revops",
) -> str:
    now = datetime.now(tz=UTC)
    exp = now - timedelta(hours=1) if expired else now + timedelta(hours=1)
    payload = {
        "sub": tenant_id,
        "slug": slug,
        "schema": schema,
        "plan": plan,
        "rpm": rpm,
        "role": role,
        "iat": now,
        "exp": exp,
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def make_admin_token(url: str, tenant_id: str) -> str:
    """Add an administrator to a tenant and return a token for them."""
    conn = psycopg2.connect(url)
    with conn, conn.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO public.users (tenant_id, email, name, role, password_hash)
            VALUES (%s, %s, 'Ana', 'admin', 'x') RETURNING id
            """,
            (tenant_id, f"{uuid.uuid4().hex}@example.com"),
        )
        user_id = str(cursor.fetchone()[0])
    conn.close()
    claims = {"sub": tenant_id, "uid": user_id, "ver": 1}
    return jwt.encode(claims, JWT_SECRET, algorithm=JWT_ALGORITHM)


@pytest.fixture
def valid_token() -> str:
    return _make_token()


@pytest.fixture
def expired_token() -> str:
    return _make_token(expired=True)


@pytest.fixture
def other_tenant_token() -> str:
    return _make_token(
        tenant_id="22222222-2222-2222-2222-222222222222",
        slug="other-corp",
        schema="tenant_other_corp",
    )


# ---------------------------------------------------------------------------
# Tenant data
# ---------------------------------------------------------------------------

_SEED_SQL = """
    WITH a AS (
        INSERT INTO accounts (domain, name, industry, arr_band)
        VALUES (%(domain)s, 'Acme Corp', 'Technology', 'ENTERPRISE') RETURNING id, domain),
    m AS (
        INSERT INTO committee_members (account_id, email, title, seniority_level)
        SELECT id, 'cfo@' || domain, 'CFO', 'C_SUITE' FROM a RETURNING id, account_id),
    t AS (
        INSERT INTO fct_outreach_touch (event_id, account_id, account_domain, member_id, channel,
                                        direction, touch_type, occurred_at)
        SELECT 'touch-1', a.id, a.domain, m.id, 'EMAIL', 'OUTBOUND', 'EMAIL_SENT',
               NOW() - INTERVAL '1 day' FROM a, m),
    e AS (
        INSERT INTO raw_email_engagements (event_id, account_domain, contact_email,
            event_type, engagement_type, signal_strength, occurred_at, ingested_at)
        SELECT 'open-1', domain, 'cfo@' || domain, 'email_engagement', 'OPENED', 'WEAK',
               NOW(), NOW() FROM a),
    f AS (
        INSERT INTO account_fatigue_scores (account_id, account_domain, score, severity,
                                            components, computed_at)
        SELECT id, domain, 72.5, 'HIGH',
               '[{"name": "frequency", "score": 90, "weight": 0.3, "weighted_score": 27}]',
               NOW() FROM a),
    s AS (
        INSERT INTO account_scores (account_id, account_domain, score_type, score, confidence,
                                    risk_level, signal_breakdown, model_version,
                                    computed_at)
        SELECT id, domain, 'INTENT'::score_type, 61.2, 0.8, NULL::churn_risk_level, '{}'::jsonb,
               'test', NOW() FROM a
        UNION ALL
        SELECT id, domain, 'CHURN', 0.5512, NULL, 'HIGH', '{}', 'test', NOW() FROM a)
    INSERT INTO next_best_actions (account_id, account_domain, action_type, priority, rationale,
                                   fatigue_score, intent_score, churn_probability, expires_at)
    SELECT id, domain, 'COOLDOWN', 2, 'High fatigue', 72.5, 61.2, 0.5512,
           NOW() + INTERVAL '1 day' FROM a
"""


def seed_account(url: str, schema: str, domain: str = "acme.com") -> None:
    """Add an account with one person, one contact, one response, scores and an action."""
    conn = psycopg2.connect(url)
    with conn, conn.cursor() as cursor:
        cursor.execute(f'SET search_path = "{schema}", public')
        cursor.execute(_SEED_SQL, {"domain": domain})
    conn.close()


@pytest.fixture(scope="session")
def seeded_tenant(postgres_url: str) -> str:
    """The tenant that the default token belongs to."""
    from storage.migrate import create_tenant

    create_tenant(postgres_url, MOCK_TENANT_SLUG, "Test Corp")
    conn = psycopg2.connect(postgres_url)
    with conn, conn.cursor() as cursor:
        cursor.execute(
            "UPDATE public.tenants SET id = %s WHERE slug = %s", (MOCK_TENANT_ID, MOCK_TENANT_SLUG)
        )
    conn.close()
    seed_account(postgres_url, MOCK_SCHEMA)
    return MOCK_TENANT_ID


class FakePublisher:
    """Records signals instead of sending them to Kafka."""

    def __init__(self) -> None:
        self.sent: list[tuple[object, ...]] = []

    async def publish(self, *signal: object) -> str:
        self.sent.append(signal)
        return "33333333-3333-3333-3333-333333333333"


# ---------------------------------------------------------------------------
# Mock tenant context
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_tenant() -> TenantContext:
    return TenantContext(
        tenant_id=MOCK_TENANT_ID,
        tenant_slug=MOCK_TENANT_SLUG,
        schema_name=MOCK_SCHEMA,
        plan="growth",
        rate_limit_rpm=60,
        role="admin",
    )


# ---------------------------------------------------------------------------
# Test app and client
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def app(test_settings, seeded_tenant):
    app = create_app(settings=test_settings)
    app.state.publisher = FakePublisher()
    return app


@pytest.fixture
def real_client(app, test_settings) -> Iterator[TestClient]:
    """TestClient without authentication overrides: requests need a real token."""
    app.dependency_overrides[get_settings] = lambda: test_settings
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def client(app, mock_tenant, test_settings) -> Iterator[TestClient]:
    """TestClient with auth dependency overridden to return mock_tenant."""
    app.dependency_overrides[get_current_tenant] = lambda: mock_tenant
    app.dependency_overrides[get_settings] = lambda: test_settings
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def authed_client(client, valid_token) -> TestClient:
    """TestClient that sends a real JWT (dependency NOT overridden)."""
    return client


@pytest.fixture
def admin_client(app, test_settings) -> Iterator[TestClient]:
    """TestClient with admin dependency overridden."""
    app.dependency_overrides[require_admin] = lambda: None
    app.dependency_overrides[get_settings] = lambda: test_settings
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    app.dependency_overrides.clear()
