"""Preview, save and go back, through the API."""

from __future__ import annotations

import copy

import psycopg2
import pytest

from api.tests.conftest import MOCK_SCHEMA


@pytest.fixture
def current(client) -> dict:
    return client.get("/v1/playbook").json()


def _with(settings: dict, **thresholds: float) -> dict:
    changed = copy.deepcopy(settings)
    changed["fatigue_thresholds"].update(thresholds)
    return changed


def _save(client, base: int, settings: dict, note: str | None = None):
    body = {"base_version": base, "settings": settings, "note": note}
    return client.put("/v1/playbook", json=body)


def test_apply_and_reverse(client, current):
    strict = _with(current["settings"], high=40)
    saved = _save(client, current["version"], strict, "Fewer contacts")
    assert saved.status_code == 200
    assert saved.json()["version"] == current["version"] + 1
    assert client.get("/v1/playbook").json()["settings"] == strict

    versions = client.get("/v1/playbook/versions").json()
    assert versions[0]["note"] == "Fewer contacts"
    assert versions[-1]["version"] == 0
    back = _save(client, versions[0]["version"], versions[-1]["settings"])
    assert back.json()["settings"] == current["defaults"]


def test_second_editor_does_not_overwrite_the_first(client, current):
    changed = _with(current["settings"], medium=35)
    assert _save(client, current["version"], changed).status_code == 200
    assert _save(client, current["version"], changed).status_code == 409


def test_safety_limit(client, current):
    response = _save(client, current["version"], _with(current["settings"], high=79))
    assert response.status_code == 422


def test_preview_counts_affected_accounts_and_stores_nothing(client, current):
    same = client.post("/v1/playbook/preview", json=current["settings"]).json()
    assert (same["affected"], same["examples"]) == (0, [])
    assert same["accounts"] >= 1

    settings = copy.deepcopy(current["settings"])
    settings["churn_thresholds"] = {"medium": 0.05, "high": 0.2, "critical": 0.5}
    changed = client.post("/v1/playbook/preview", json=settings).json()
    example = next(e for e in changed["examples"] if e["domain"] == "acme.com")
    # The seeded probability is 0.5512
    assert example["before"]["churn_risk_level"] == "HIGH"
    assert example["after"]["churn_risk_level"] == "CRITICAL"
    assert example["after"]["action_type"] == "DEAL_REVIEW"
    assert client.get("/v1/playbook").json()["version"] == current["version"]


def test_versions_cannot_be_changed_by_the_service(client, current, postgres_url):
    assert _save(client, current["version"], current["settings"]).status_code == 200
    conn = psycopg2.connect(postgres_url)
    with conn.cursor() as cursor:
        cursor.execute(f'SET ROLE "{MOCK_SCHEMA}"; SET search_path = "{MOCK_SCHEMA}"')
        with pytest.raises(psycopg2.errors.InsufficientPrivilege):
            cursor.execute("UPDATE tenant_playbooks SET note = 'x'")
    conn.close()
