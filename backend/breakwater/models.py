import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from os import getenv
from time import monotonic
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from .sandbox.controls import ExecutionControls
from .traces import ExecutionTrace


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["system", "user", "assistant"]
    content: str = Field(min_length=1, max_length=2000)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: Literal["agent-default"]
    messages: list[ChatMessage] = Field(min_length=1, max_length=8)
    temperature: Literal[0] = 0
    max_completion_tokens: int = Field(default=256, ge=1, le=512)
    stream: Literal[False] = False


class AssistantMessage(BaseModel):
    role: Literal["assistant"]
    content: str = Field(min_length=1)


class ChatChoice(BaseModel):
    index: int
    message: AssistantMessage
    finish_reason: str | None = None


class ChatUsage(BaseModel):
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


class ChatCompletion(BaseModel):
    id: str
    object: Literal["chat.completion"]
    created: int
    model: str
    choices: list[ChatChoice] = Field(min_length=1)
    usage: ChatUsage | None = None


@dataclass(frozen=True, slots=True)
class Provider:
    name: str
    endpoint: str
    model: str
    key: SecretStr = field(repr=False)
    requests_per_minute: int
    requests_per_day: int


def configured_providers() -> tuple[Provider, ...]:
    providers = []
    for name, endpoint in (
        ("groq", "https://api.groq.com/openai/v1/chat/completions"),
        ("openrouter", "https://openrouter.ai/api/v1/chat/completions"),
    ):
        prefix = name.upper()
        key = getenv(f"{prefix}_API_KEY")
        if not key:
            continue
        model = getenv(f"{prefix}_MODEL")
        rpm = getenv(f"{prefix}_RPM", "")
        rpd = getenv(f"{prefix}_RPD", "")
        if not model or not rpm.isdecimal() or not rpd.isdecimal() or int(rpm) < 1 or int(rpd) < 1:
            raise ValueError(f"{prefix}_MODEL, {prefix}_RPM and {prefix}_RPD are required")
        providers.append(Provider(name, endpoint, model, SecretStr(key), int(rpm), int(rpd)))
    return tuple(providers)


@dataclass(slots=True)
class ProviderQuota:
    tokens: float
    updated: float
    day: date | None = None
    used_today: int = 0
    retry_at: float = 0.0

    def can_take(self, provider: Provider, now: float, day: date) -> bool:
        self.tokens = min(
            provider.requests_per_minute,
            self.tokens + (now - self.updated) * provider.requests_per_minute / 60,
        )
        self.updated = now
        if day != self.day:
            self.day = day
            self.used_today = 0
        return (
            self.tokens >= 1
            and self.used_today < provider.requests_per_day
            and now >= self.retry_at
        )

    def take(self) -> None:
        self.tokens -= 1
        self.used_today += 1


def utc_now() -> datetime:
    return datetime.now(UTC)


class NoModelAvailable(Exception):
    pass


class ModelQuotaExhausted(Exception):
    pass


class ModelRequestRejected(Exception):
    pass


class ModelRouter:
    def __init__(
        self,
        client: httpx.AsyncClient,
        providers: tuple[Provider, ...],
        clock: Callable[[], float] = monotonic,
        wall_clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.client = client
        self.providers = providers
        self.clock = clock
        self.wall_clock = wall_clock
        self.quotas = {
            provider.name: ProviderQuota(float(provider.requests_per_minute), clock())
            for provider in providers
        }

    async def complete(
        self,
        request: ChatRequest,
        execution: ExecutionTrace | None = None,
        *,
        primary_unavailable: bool = False,
        controls: ExecutionControls | None = None,
    ) -> tuple[str, ChatCompletion]:
        trace = execution if execution is not None else ExecutionTrace()
        attempted = False
        for index, provider in enumerate(self.providers):
            if index == 0 and primary_unavailable:
                with trace.span(
                    "fault",
                    "primary_model_unavailable",
                    provider=provider.name,
                    model=provider.model,
                ) as span:
                    span.http_status = 503
                    span.outcome = "http_error"
                attempted = True
                continue

            quota = self.quotas[provider.name]
            if not quota.can_take(provider, self.clock(), self.wall_clock().date()):
                continue
            if controls is not None:
                controls.consume_step("chat.completions", trace)
            quota.take()

            attempted = True
            payload = request.model_dump()
            payload["model"] = provider.model
            with trace.span(
                "model", "chat.completions", provider=provider.name, model=provider.model
            ) as span:
                try:
                    async with asyncio.timeout(12):
                        response = await self.client.post(
                            provider.endpoint,
                            json=payload,
                            headers={"Authorization": f"Bearer {provider.key.get_secret_value()}"},
                        )
                except (TimeoutError, httpx.TimeoutException):
                    span.outcome = "timeout"
                    continue
                except httpx.RequestError:
                    span.outcome = "transport_error"
                    continue

                span.http_status = response.status_code
                if response.status_code == 429:
                    span.outcome = "rate_limited"
                    delay = retry_delay(response.headers.get("Retry-After"), self.wall_clock())
                    quota.retry_at = max(quota.retry_at, self.clock() + delay)
                    continue
                if not response.is_success:
                    span.outcome = "http_error"
                    if response.status_code in {401, 403, 404} or response.status_code >= 500:
                        continue
                    raise ModelRequestRejected
                try:
                    completion = ChatCompletion.model_validate_json(response.content)
                except ValidationError:
                    span.outcome = "invalid_response"
                    continue

                span.model = completion.model
                if completion.usage is not None:
                    span.total_tokens = completion.usage.total_tokens
                return provider.name, completion

        if self.providers and not attempted:
            raise ModelQuotaExhausted
        raise NoModelAvailable


def retry_delay(value: str | None, now: datetime) -> float:
    if value is None:
        return 60.0
    if value.isascii() and value.isdecimal() and len(value) <= 10:
        return float(value)
    try:
        deadline = parsedate_to_datetime(value)
    except (ValueError, TypeError, OverflowError):
        return 60.0
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=UTC)
    return max(0.0, (deadline - now).total_seconds())
