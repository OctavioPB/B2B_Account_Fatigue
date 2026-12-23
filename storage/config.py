"""Settings for services that use PostgreSQL directly."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class StorageSettings(BaseSettings):
    """Connection, tenant and encryption settings, loaded from the environment."""

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", case_sensitive=False, extra="ignore"
    )

    database_url: str = Field(..., description="PostgreSQL DSN")
    database_pool_min: int = Field(1, ge=0, description="Connections kept open")
    database_pool_max: int = Field(10, ge=1, description="Most connections per process")
    redis_url: str = Field("redis://localhost:6379/0", description="Redis DSN")
    default_tenant_slug: str = Field(
        "", description="Tenant for events without a tenant_id. Leave empty in production"
    )
    encryption_key: str = Field("", description="Fernet key for stored tokens and secrets")
    hubspot_client_id: str = Field("", description="HubSpot app client id")
    hubspot_client_secret: str = Field("", description="HubSpot app client secret")
    hubspot_redirect_uri: str = Field(
        "http://localhost:3000/connections/hubspot",
        description="Dashboard page that HubSpot returns to. Must match the app settings",
    )
    hubspot_webhook_url: str = Field(
        "", description="Public URL of the webhook endpoint, exactly as entered in HubSpot"
    )
    dashboard_url: str = Field("http://localhost:3000", description="For links in messages")
    feature_recovery_model: bool = Field(
        False, description="Contact load and the date of the next contact (ADR 0011)"
    )
    feature_exploration: bool = Field(
        False, description="Vary between acceptable actions, and test them (ADR 0012)"
    )
    smtp_host: str = Field("", description="Mail server with STARTTLS. Empty turns email off")
    smtp_port: int = Field(587, description="Mail server port")
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from: str = Field("harmoni@localhost", description="Sender of the weekly summary")


@lru_cache(maxsize=1)
def get_storage_settings() -> StorageSettings:
    """Return the settings, read once per process."""
    return StorageSettings()
