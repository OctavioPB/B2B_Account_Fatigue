"""The onboarding commands."""

from __future__ import annotations

import pytest

from scripts.create_user import create
from scripts.issue_jwt import issue
from scripts.seed_accounts import read_rows, seed


@pytest.fixture
def _environment(postgres_url, monkeypatch):
    from api.config import get_settings
    from storage.config import get_storage_settings

    monkeypatch.setenv("DATABASE_URL", postgres_url)
    monkeypatch.setenv("API_SECRET_KEY", "x" * 32)
    monkeypatch.setenv("HARMONI_ADMIN_TOKEN", "x")
    get_settings.cache_clear()
    get_storage_settings.cache_clear()
    yield
    get_settings.cache_clear()
    get_storage_settings.cache_clear()


async def test_seed_twice_keeps_known_values(postgres_url, tenant_db, tmp_path):
    file = tmp_path / "a.csv"
    file.write_text("domain,display_name,arr_band\nAcme.com,Acme,smb\nbeta.com,,\n")
    await seed(tenant_db.tenant.slug, read_rows(file), postgres_url)
    file.write_text("domain,industry\nacme.com,Retail\n")
    await seed(tenant_db.tenant.slug, read_rows(file), postgres_url)
    async with tenant_db.acquire() as conn:
        rows = await conn.fetch("SELECT domain, name, industry, arr_band FROM accounts ORDER BY 1")
    assert [tuple(r) for r in rows] == [
        ("acme.com", "Acme", "Retail", "SMB"),
        ("beta.com", None, None, None),
    ]


def test_every_invalid_line_is_reported(tmp_path):
    file = tmp_path / "a.csv"
    file.write_text("domain,arr_band,employee_count\nnot a domain,,\na.com,HUGE,\nb.com,,many\n")
    with pytest.raises(SystemExit) as error:
        read_rows(file)
    assert all(f"line {n}" in str(error.value) for n in (2, 3, 4))


@pytest.mark.usefixtures("_environment")
async def test_token_and_user(make_tenant):
    import jwt

    tenant = make_tenant()
    claims = jwt.decode(await issue(tenant.slug, "seller", 1), "x" * 32, algorithms=["HS256"])
    assert (claims["sub"], claims["role"]) == (tenant.id, "seller")
    email = f"{tenant.slug}@example.com"
    assert len(await create(tenant.slug, email, "Ana", "admin")) >= 40
    with pytest.raises(SystemExit):
        await create(tenant.slug, email, "Ana", "admin")
    with pytest.raises(SystemExit):
        await issue("nobody", "viewer", 1)
