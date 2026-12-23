"""Settings of the agent workflows."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from storage.config import StorageSettings


class AgentSettings(StorageSettings):
    """Loaded from the environment, like the other services."""

    feature_agent_workflows: bool = Field(False, description="Allow agent workflows")
    agent_provider: Literal["anthropic", "openai"] = "anthropic"
    agent_model: str = Field("", description="Empty uses the provider's default model")
    anthropic_api_key: str = ""
    openai_api_key: str = ""
