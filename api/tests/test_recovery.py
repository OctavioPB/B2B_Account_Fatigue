"""Recovery forecasts, what-if questions and the certainty of scores."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import psycopg2
import pytest

from api.config import get_settings
from api.tests.conftest import make_admin_token, seed_account

URL = "/v1/accounts/acme.com/recovery"


@pytest.fixture
def ana(real_client, postgres_url, make_tenant):
    tenant = make_tenant("rec")
    seed_account(postgres_url, tenant.schema_name)
    real_client.headers["Authorization"] = f"Bearer {make_admin_token(postgres_url, tenant.id)}"

    def _sql(statement, *values):
        conn = psycopg2.connect(postgres_url)
        with conn, conn.cursor() as cursor:
            cursor.execute(f"SET search_path TO {tenant.schema_name}, public")
            cursor.execute(statement, values)
        conn.close()

    real_client.sql = _sql
    yield real_client
    del real_client.headers["Authorization"]


def test_forecast(ana):
    ana.sql(
        "INSERT INTO fct_outreach_touch (event_id, account_id, account_domain, channel, "
        "direction, touch_type, occurred_at) SELECT 'r' || i, id, domain, 'EMAIL', 'OUTBOUND', "
        "'EMAIL_SENT', NOW() - i * INTERVAL '6 hours' FROM accounts, generate_series(1, 14) i"
    )
    body = ana.get(URL).json()
    assert (body["model_version"], body["sets_pauses"]) == ("built-in", False)
    current = body["current"]
    assert current["level_low"] < current["level"] < current["level_high"]
    assert current["ready_low"] < current["ready_at"] < current["ready_high"]
    assert len(body["curve"]) == 76
    assert body["curve"][30]["level"] == pytest.approx(current["level"], abs=0.1)
    assert body["with_plan"] is None


def test_what_if(ana):
    at = datetime.now(UTC) + timedelta(days=3)
    plan = [{"at": at.isoformat(), "channel": c} for c in ("EMAIL", "PHONE", "EMAIL")]
    body = ana.post(f"{URL}/what-if", json={"contacts": plan}).json()
    assert body["with_plan"]["level"] > body["without_plan"]["level"]
    assert body["with_plan"]["ready_at"] > body["current"]["ready_at"]
    # Nothing was stored
    assert ana.get(URL).json()["current"]["level"] == pytest.approx(
        body["current"]["level"], abs=0.1
    )


@pytest.mark.parametrize(
    "contacts",
    [
        [],
        [{"at": "2020-01-01T00:00:00Z"}],
        [{"at": "2099-01-01"}],
        [{"at": "2026-01-01T00:00:00Z", "channel": "FAX"}],
    ],
)
def test_what_if_needs_a_near_date(ana, contacts):
    assert ana.post(f"{URL}/what-if", json={"contacts": contacts}).status_code == 422


def test_off_by_default(app, ana):
    settings = app.dependency_overrides[get_settings]()
    off = settings.model_copy(update={"feature_recovery_model": False})
    before = app.dependency_overrides[get_settings]
    app.dependency_overrides[get_settings] = lambda: off
    try:
        assert ana.get(URL).status_code == 503
    finally:
        app.dependency_overrides[get_settings] = before


def test_scores_show_their_range(ana):
    summary = ana.get("/v1/accounts/acme.com").json()
    # A score from before the ranges existed
    assert summary["churn"]["evidence"] is None
    evidence = {"low": 0.2, "high": 0.8, "status": "insufficient", "missing": ["FEW_SIGNALS"]}
    breakdown = {
        "evidence": evidence,
        "trained_on": "TENANT",
        "time_to_loss": {"within_weeks": {"4": 0.1, "8": 0.2, "12": 0.3}, "median_week": None},
    }
    ana.sql("UPDATE account_scores SET signal_breakdown = %s", json.dumps(breakdown))
    summary = ana.get("/v1/accounts/acme.com").json()
    for score in ("intent", "churn"):
        assert summary[score]["evidence"] == evidence
        assert summary[score]["trained_on"] == "TENANT"
    assert summary["churn"]["time_to_loss"]["within_weeks"]["8"] == 0.2
    assert summary["churn"]["signal_breakdown"] == {}
