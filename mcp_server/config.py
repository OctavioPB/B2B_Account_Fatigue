"""Settings of the MCP server."""

from __future__ import annotations

from pydantic import Field, field_validator

from storage.config import StorageSettings


class McpSettings(StorageSettings):
    """Loaded from the environment, like the other services."""

    feature_mcp_server: bool = Field(False, description="Allow the server to start")
    feature_governor: bool = Field(False, description="The server needs the Governor")
    api_secret_key: str = Field(..., description="Same key as the API")
    jwt_algorithm: str = "HS256"
    mcp_public_url: str = Field("http://localhost:8001", description="Address that agents use")
    mcp_port: int = 8001

    @field_validator("mcp_public_url", "dashboard_url")
    @classmethod
    def _without_slash(cls, value: str) -> str:
        return value.rstrip("/")

    @property
    def mcp_resource(self) -> str:
        """The audience of access tokens."""
        return f"{self.mcp_public_url}/mcp"
