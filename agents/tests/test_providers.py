"""Both SDKs against simulated HTTP answers."""

from __future__ import annotations

import json
from decimal import Decimal

import anthropic
import httpx
import httpx2
import openai
import pytest
from pydantic import BaseModel, ConfigDict

from agents.config import AgentSettings
from agents.providers import (
    AnthropicProvider,
    ModelRequest,
    OpenAIProvider,
    ProviderError,
    Usage,
    create_provider,
    price_of,
)
from storage import circuit_breakers

REQUEST = ModelRequest("Rules", "Evidence")


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    word: str


@pytest.fixture(autouse=True)
def _new_breakers(monkeypatch):
    monkeypatch.setattr(circuit_breakers, "_REGISTRY", {})


def _claude(reply, sent=None):
    def _handle(request):
        if sent is not None:
            sent.append(json.loads(request.content))
        return httpx2.Response(reply[0], json=reply[1])

    http = anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(_handle))
    client = anthropic.AsyncAnthropic(api_key="k", max_retries=0, http_client=http)
    return AnthropicProvider("claude-opus-5-6", client)


def _claude_body(text='{"word": "yes"}', stop="end_turn"):
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-6",
        "content": [{"type": "text", "text": text}] if text else [],
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {"input_tokens": 100, "cache_read_input_tokens": 50, "output_tokens": 20},
    }


def _gpt(reply, sent=None):
    def _handle(request):
        if sent is not None:
            sent.append(json.loads(request.content))
        return httpx.Response(reply[0], json=reply[1])

    http = httpx.AsyncClient(transport=httpx.MockTransport(_handle))
    client = openai.AsyncOpenAI(api_key="k", max_retries=0, http_client=http)
    return OpenAIProvider("gpt-6.3-astra", client)


def _gpt_body(content=None, status="completed"):
    part = content or {"type": "output_text", "text": '{"word": "yes"}', "annotations": []}
    return {
        "id": "resp_1",
        "object": "response",
        "created_at": 0,
        "model": "gpt-6.3-astra",
        "status": status,
        "output": [
            {"id": "m", "type": "message", "role": "assistant", "status": status, "content": [part]}
        ],
        "parallel_tool_calls": False,
        "tool_choice": "auto",
        "tools": [],
        "usage": {
            "input_tokens": 150,
            "input_tokens_details": {"cached_tokens": 50},
            "output_tokens": 20,
            "output_tokens_details": {"reasoning_tokens": 5},
            "total_tokens": 170,
        },
    }


@pytest.mark.parametrize(("make", "body"), [(_claude, _claude_body()), (_gpt, _gpt_body())])
async def test_answer_is_validated_and_no_tool_is_offered(make, body):
    sent: list[dict] = []
    answer = await make((200, body), sent).answer(REQUEST, Answer)
    assert answer.value == Answer(word="yes")
    assert (answer.usage.input_tokens, answer.usage.cached_tokens) == (150, 50)
    assert answer.usage.output_tokens == 20
    assert not sent[0].get("tools")
    assert '"word"' in json.dumps(sent[0])  # the schema


async def test_openai_does_not_store_the_request():
    sent: list[dict] = []
    await _gpt((200, _gpt_body()), sent).answer(REQUEST, Answer)
    assert sent[0]["store"] is False


@pytest.mark.parametrize(
    ("make", "body"),
    [
        (_claude, _claude_body("", "refusal")),
        (_claude, _claude_body("", "schema_enforcement_failed")),
        (_gpt, _gpt_body({"type": "refusal", "refusal": "no"})),
        (_gpt, _gpt_body({"type": "output_text", "text": "", "annotations": []}, "incomplete")),
    ],
)
async def test_no_usable_answer_is_billed_and_final(make, body):
    with pytest.raises(ProviderError) as error:
        await make((200, body)).answer(REQUEST, Answer)
    assert not error.value.is_temporary


@pytest.mark.parametrize("make", [_claude, _gpt])
async def test_outage_is_temporary_and_stops_further_calls(make):
    body = {"error": {"message": "x", "type": "x"}}
    sent: list[dict] = []
    provider = make((529, body), sent)
    for _ in range(8):
        with pytest.raises(ProviderError) as error:
            await provider.answer(REQUEST, Answer)
        assert error.value.is_temporary
        assert error.value.usage is not None  # nothing was billed
    assert len(sent) == 5

    rejected = make((400, body))
    rejected._breaker = circuit_breakers.CircuitBreaker("other")
    with pytest.raises(ProviderError) as error:
        await rejected.answer(REQUEST, Answer)
    assert not error.value.is_temporary


def test_cost_counts_cached_tokens_once():
    usage = Usage("claude-opus-5-6", 1_000_000, 500_000, 100_000)
    assert usage.cost(price_of("claude-opus-5-6")) == Decimal("4.1")


def test_configuration(monkeypatch):
    settings = AgentSettings(database_url="x", anthropic_api_key="", openai_api_key="k")
    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
        create_provider(settings)
    chosen = settings.model_copy(update={"agent_provider": "openai"})
    assert create_provider(chosen).model == "gpt-6.3-astra"
    with pytest.raises(ValueError, match="No price"):
        create_provider(chosen.model_copy(update={"agent_model": "unknown"}))
