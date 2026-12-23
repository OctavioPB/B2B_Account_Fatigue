"""Models without a network."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel

from agents.providers import ModelAnswer, ModelRequest, Usage

MODEL = "claude-opus-5-6"
_LINE = re.compile(r"^(E\d+) \| (\S+) \| (.+)$", re.MULTILINE)


class FakeProvider:
    """Answers with a function of the prompt and remembers the requests."""

    model = MODEL

    def __init__(self, reply: Callable[[ModelRequest], dict[str, Any]]) -> None:
        self._reply = reply
        self.requests: list[ModelRequest] = []

    async def answer(self, request: ModelRequest, schema: type[BaseModel]) -> ModelAnswer:
        self.requests.append(request)
        value = schema.model_validate(self._reply(request))
        return ModelAnswer(value, Usage(MODEL, 1_000, 0, 500))


def repeat_evidence(request: ModelRequest) -> dict[str, Any]:
    """An honest model that repeats the first facts."""
    lines = _LINE.findall(request.prompt)
    claims = [{"text": text, "evidence": [ref]} for ref, _, text in lines[:4]]
    return {
        "status": "ok",
        "changes": claims,
        "importance": [],
        "questions": ["Who decides now?"],
    }
