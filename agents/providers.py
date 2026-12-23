"""Language model providers behind one interface.

A request has a fixed output schema and no tools, so a model can only return data.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol, TypeVar

import anthropic
import openai
from pydantic import BaseModel, ValidationError

from agents.config import AgentSettings
from storage.circuit_breakers import CircuitOpenError, get_circuit_breaker

T = TypeVar("T", bound=BaseModel)

TIMEOUT_SECONDS = 60.0
_RETRIES = 1  # inside the SDK, for errors where a retry can help


@dataclass(frozen=True, slots=True)
class Price:
    """US dollars for a million tokens."""

    input: Decimal
    cached: Decimal
    output: Decimal


def _price(input_: str, cached: str, output: str) -> Price:
    return Price(Decimal(input_), Decimal(cached), Decimal(output))


#: Published prices on 2026-12-22. A model without a price cannot be used, because the
#: budget would not hold
PRICES = {
    "claude-opus-5-6": _price("4", "0.2", "20"),
    "claude-opus-5-5": _price("4", "0.2", "20"),
    "claude-opus-4-8": _price("5", "0.5", "25"),
    "claude-sonnet-5-6": _price("2", "0.1", "10"),
    "gpt-6.3-astra": _price("8", "0.4", "40"),
    "gpt-6.2-sol": _price("2", "0.1", "10"),
}
DEFAULT_MODELS = {"anthropic": "claude-opus-5-6", "openai": "gpt-6.3-astra"}


@dataclass(frozen=True, slots=True)
class Usage:
    """What a call used. ``input_tokens`` includes the cached ones."""

    model: str
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0

    def cost(self, price: Price) -> Decimal:
        """Return the cost in US dollars."""
        fresh = self.input_tokens - self.cached_tokens
        total = (
            fresh * price.input
            + self.cached_tokens * price.cached
            + self.output_tokens * price.output
        )
        return total / 1_000_000


@dataclass(frozen=True, slots=True)
class ModelRequest:
    """One question to a model."""

    system: str
    prompt: str
    max_tokens: int = 8_000


@dataclass(frozen=True, slots=True)
class ModelAnswer:
    """A validated answer."""

    value: BaseModel
    usage: Usage


class ProviderError(RuntimeError):
    """The call gave no usable answer.

    Attributes:
        usage: What was billed. None means unknown, for example after a timeout.
        is_temporary: The same request can succeed later.
    """

    def __init__(self, message: str, usage: Usage | None, is_temporary: bool = False) -> None:
        super().__init__(message)
        self.usage = usage
        self.is_temporary = is_temporary


class ModelProvider(Protocol):
    """What a workflow needs from a provider."""

    model: str

    async def answer(self, request: ModelRequest, schema: type[BaseModel]) -> ModelAnswer:
        """Return an answer that matches the schema.

        Raises:
            ProviderError: If there is none.
        """
        ...


def price_of(model: str) -> Price:
    """Return the price of a model.

    Raises:
        ValueError: If it is not known.
    """
    if model not in PRICES:
        raise ValueError(f"No price for the model {model!r}. Add it to agents/providers.py")
    return PRICES[model]


def highest_cost(model: str, request: ModelRequest) -> Decimal:
    """Estimate the highest cost of a request, to reserve it in the budget."""
    # A token has more than two characters in our prompts. The rest is the schema
    tokens = (len(request.system) + len(request.prompt)) // 2 + 2_000
    return Usage(model, tokens, 0, request.max_tokens).cost(price_of(model))


class _Provider:
    """Turns SDK errors into ProviderError, and stops calling a provider that is down."""

    def __init__(self, name: str, model: str) -> None:
        price_of(model)
        self.model = model
        self._breaker = get_circuit_breaker(f"model_{name}")
        self._nothing = Usage(model)

    async def _guard(self, call: Callable[[], Awaitable[Any]], sdk: Any) -> Any:
        rejected: list[Exception] = []

        async def _run() -> Any:
            try:
                return await call()
            except sdk.APIStatusError as exc:
                if exc.status_code >= 500 or exc.status_code == 429:
                    raise
                rejected.append(exc)  # our mistake, not an outage
            except ValidationError as exc:
                rejected.append(exc)
            return None

        try:
            answer = await self._breaker(_run)()
        except CircuitOpenError as exc:
            raise ProviderError("The model provider is not available", self._nothing, True) from exc
        except sdk.APITimeoutError as exc:
            raise ProviderError("The model did not answer in time", None, True) from exc
        except sdk.APIStatusError as exc:
            raise ProviderError(f"Provider error {exc.status_code}", self._nothing, True) from exc
        except sdk.APIConnectionError as exc:
            raise ProviderError("The model provider cannot be reached", None, True) from exc
        if rejected:
            if isinstance(rejected[0], ValidationError):
                raise ProviderError("The answer does not match the schema", None)
            raise ProviderError(f"Request rejected: {type(rejected[0]).__name__}", self._nothing)
        return answer


class AnthropicProvider(_Provider):
    """Claude, through the Messages API."""

    def __init__(self, model: str, client: anthropic.AsyncAnthropic) -> None:
        super().__init__("anthropic", model)
        self._client = client

    async def answer(self, request: ModelRequest, schema: type[BaseModel]) -> ModelAnswer:
        """See ModelProvider."""
        response = await self._guard(
            lambda: self._client.beta.messages.parse(
                model=self.model,
                max_tokens=request.max_tokens,
                system=request.system,
                messages=[{"role": "user", "content": request.prompt}],
                output_config={"effort": "medium"},
                output_format=schema,
                # A declined request runs again on the model that Anthropic recommends
                fallbacks="default",
                betas=["server-side-fallback-2026-07-01"],
            ),
            anthropic,
        )
        used = response.usage
        cached = used.cache_read_input_tokens or 0
        written = used.cache_creation_input_tokens or 0
        usage = Usage(
            response.model, used.input_tokens + cached + written, cached, used.output_tokens
        )
        if response.stop_reason != "end_turn" or response.parsed_output is None:
            raise ProviderError(f"No usable answer: {response.stop_reason}", usage)
        return ModelAnswer(response.parsed_output, usage)


class OpenAIProvider(_Provider):
    """OpenAI models, through the Responses API."""

    def __init__(self, model: str, client: openai.AsyncOpenAI) -> None:
        super().__init__("openai", model)
        self._client = client

    async def answer(self, request: ModelRequest, schema: type[BaseModel]) -> ModelAnswer:
        """See ModelProvider."""
        response = await self._guard(
            lambda: self._client.responses.parse(
                model=self.model,
                instructions=request.system,
                input=request.prompt,
                max_output_tokens=request.max_tokens,
                text_format=schema,
                store=False,
            ),
            openai,
        )
        used = response.usage
        usage = Usage(
            response.model,
            used.input_tokens,
            used.input_tokens_details.cached_tokens,
            used.output_tokens,
        )
        if response.status != "completed" or response.output_parsed is None:
            raise ProviderError(f"No usable answer: {response.status}", usage)
        return ModelAnswer(response.output_parsed, usage)


def create_provider(settings: AgentSettings) -> ModelProvider:
    """Return the configured provider.

    Raises:
        ValueError: If its key or the model's price is missing.
    """
    name = settings.agent_provider
    model = settings.agent_model or DEFAULT_MODELS[name]
    key = settings.anthropic_api_key if name == "anthropic" else settings.openai_api_key
    if not key:
        raise ValueError(f"{name.upper()}_API_KEY is missing")
    options: dict[str, Any] = {
        "api_key": key,
        "timeout": TIMEOUT_SECONDS,
        "max_retries": _RETRIES,
    }
    if name == "anthropic":
        return AnthropicProvider(model, anthropic.AsyncAnthropic(**options))
    return OpenAIProvider(model, openai.AsyncOpenAI(**options))
