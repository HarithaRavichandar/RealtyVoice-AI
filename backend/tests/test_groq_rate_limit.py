# -*- coding: utf-8 -*-
"""A per-minute rate limit is waited out; it is not an exhausted quota.

Regression for a real Groq 429 whose message ended with an "upgrade ...
settings/billing" link: the word "billing" made it look like a hard quota, so
it was never retried and a turn that had already spent a live-search credit
was thrown away.
"""

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from backend.orchestrator.providers import (
    GroqProvider,
    GroqRateLimitError,
    Message,
    MessageRole,
)
from backend.orchestrator.providers.groq_provider import GroqQuotaExceededError
from backend.orchestrator.providers.base import ProviderResponse
from backend.orchestrator.providers.failures import (
    FailureKind,
    is_quota_response,
    retry_after_seconds,
)
from backend.orchestrator.services import agent_service
from backend.orchestrator.services.agent_service import _chat_with_retry, _retry_wait

# The shape of a real Groq per-minute response (identifiers removed).
TPM_BODY = json.dumps({"error": {
    "message": (
        "Rate limit reached for model `openai/gpt-oss-20b` in organization `org_x` "
        "service tier `on_demand` on tokens per minute (TPM): Limit 8000, Used 4076, "
        "Requested 5339. Please try again in 10.6125s. Need more tokens? Upgrade to "
        "Dev Tier today at https://console.groq.com/settings/billing"),
    "type": "tokens", "code": "rate_limit_exceeded"}})

TPD_BODY = json.dumps({"error": {
    "message": (
        "Rate limit reached for model `m` on tokens per day (TPD): Limit 100000, "
        "Used 99990, Requested 500. Please try again in 14m2s. Upgrade at "
        "https://console.groq.com/settings/billing"),
    "type": "tokens", "code": "rate_limit_exceeded"}})


# ---------------------------------------------------------------------------
# classification
# ---------------------------------------------------------------------------

def test_per_minute_limit_is_a_rate_limit_not_a_quota():
    assert is_quota_response(429, TPM_BODY) is False


@pytest.mark.parametrize(
    "body",
    [
        TPD_BODY,  # a daily limit really is used up until it resets
        '{"error": "You exceeded your current quota"}',
        "insufficient credits",
        "Quota exceeded for this plan",
        "requests per minute exceeded, insufficient credit balance",
    ],
)
def test_real_quota_wording_is_still_a_quota(body):
    assert is_quota_response(429, body) is True


def test_other_statuses_unchanged():
    assert is_quota_response(402, "") is True
    assert is_quota_response(429, "") is False
    assert is_quota_response(500, TPD_BODY) is False


@pytest.mark.parametrize(
    "headers, body, expected",
    [
        ({"retry-after": "7"}, TPM_BODY, "7"),
        ({}, TPM_BODY, "11"),
        ({}, "Please try again in 250ms.", "1"),
        ({}, "Please try again in 19.29s.", "20"),
        ({}, "slow down", None),
        ({}, "", None),
        (None, None, None),
    ],
)
def test_retry_after_seconds(headers, body, expected):
    assert retry_after_seconds(headers, body) == expected


# ---------------------------------------------------------------------------
# provider
# ---------------------------------------------------------------------------

def _provider(handler):
    return GroqProvider(
        api_key="test-api-key", model="openai/gpt-oss-20b",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


def _call(provider):
    return provider.chat_completion([Message(role=MessageRole.USER, content="hi")])


def test_provider_reports_per_minute_limit_as_rate_limited_with_wait():
    provider = _provider(lambda request: httpx.Response(429, text=TPM_BODY))
    with pytest.raises(GroqRateLimitError) as caught:
        asyncio.run(_call(provider))
    assert not isinstance(caught.value, GroqQuotaExceededError)
    assert caught.value.failure_kind is FailureKind.RATE_LIMITED
    assert caught.value.retry_after == "11"


def test_provider_still_reports_a_daily_limit_as_quota():
    provider = _provider(lambda request: httpx.Response(429, text=TPD_BODY))
    with pytest.raises(GroqQuotaExceededError) as caught:
        asyncio.run(_call(provider))
    assert caught.value.failure_kind is FailureKind.QUOTA_EXCEEDED


# ---------------------------------------------------------------------------
# retry wait
# ---------------------------------------------------------------------------

class Scripted:
    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    async def chat_completion(self, messages, tools=None, **kwargs):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


@pytest.fixture
def sleeps(monkeypatch):
    waited = []

    async def fake_sleep(seconds):
        waited.append(seconds)

    monkeypatch.setattr(agent_service.asyncio, "sleep", fake_sleep)
    return waited


@pytest.mark.asyncio
async def test_waits_as_long_as_the_provider_asks_then_succeeds(sleeps):
    provider = Scripted(GroqRateLimitError("x", retry_after="11"), ProviderResponse(content="ok"))
    result = await _chat_with_retry(provider, [], [])
    assert result.content == "ok" and provider.calls == 2
    assert sleeps == [11.5]


@pytest.mark.asyncio
async def test_never_waits_less_than_the_default_delay(sleeps):
    provider = Scripted(GroqRateLimitError("x", retry_after="0"), ProviderResponse(content="ok"))
    await _chat_with_retry(provider, [], [])
    assert sleeps == [agent_service._PROVIDER_RETRY_DELAY]


@pytest.mark.asyncio
async def test_unknown_wait_uses_the_default(sleeps):
    provider = Scripted(GroqRateLimitError("x"), ProviderResponse(content="ok"))
    await _chat_with_retry(provider, [], [])
    assert sleeps == [agent_service._PROVIDER_RETRY_DELAY]


@pytest.mark.asyncio
async def test_a_wait_that_is_too_long_fails_at_once(sleeps):
    provider = Scripted(GroqRateLimitError("x", retry_after="120"))
    with pytest.raises(GroqRateLimitError):
        await _chat_with_retry(provider, [], [])
    assert sleeps == [] and provider.calls == 1


@pytest.mark.asyncio
async def test_a_real_quota_is_not_retried(sleeps):
    provider = Scripted(GroqQuotaExceededError("quota", retry_after="3"))
    with pytest.raises(GroqQuotaExceededError):
        await _chat_with_retry(provider, [], [])
    assert sleeps == [] and provider.calls == 1


@pytest.mark.asyncio
async def test_rate_limit_is_retried_up_to_the_configured_number(sleeps, monkeypatch):
    from backend import config

    monkeypatch.setattr(config, "LLM_RATE_LIMIT_MAX_RETRIES", 3)
    limited = lambda: GroqRateLimitError("x", retry_after="2")  # noqa: E731
    provider = Scripted(limited(), limited(), limited(), ProviderResponse(content="ok"))
    result = await _chat_with_retry(provider, [], [])
    assert result.content == "ok" and provider.calls == 4 and sleeps == [2.5, 2.5, 2.5]


@pytest.mark.asyncio
async def test_gives_up_after_the_configured_retries(sleeps, monkeypatch):
    from backend import config

    monkeypatch.setattr(config, "LLM_RATE_LIMIT_MAX_RETRIES", 2)
    provider = Scripted(*[GroqRateLimitError("x", retry_after="2") for _ in range(3)])
    with pytest.raises(GroqRateLimitError):
        await _chat_with_retry(provider, [], [])
    assert provider.calls == 3 and len(sleeps) == 2


@pytest.mark.asyncio
async def test_zero_keeps_the_old_single_retry(sleeps, monkeypatch):
    from backend import config

    monkeypatch.setattr(config, "LLM_RATE_LIMIT_MAX_RETRIES", 0)
    provider = Scripted(GroqRateLimitError("x", retry_after="2"), GroqRateLimitError("x", retry_after="2"))
    with pytest.raises(GroqRateLimitError):
        await _chat_with_retry(provider, [], [])
    assert provider.calls == 2 and len(sleeps) == 1


@pytest.mark.asyncio
async def test_total_wait_is_capped(sleeps, monkeypatch):
    from backend import config

    monkeypatch.setattr(config, "LLM_RATE_LIMIT_MAX_RETRIES", 5)
    provider = Scripted(*[GroqRateLimitError("x", retry_after="29") for _ in range(6)])
    with pytest.raises(GroqRateLimitError):
        await _chat_with_retry(provider, [], [])
    assert sum(sleeps) <= agent_service._MAX_TOTAL_RETRY_WAIT and len(sleeps) == 3


@pytest.mark.asyncio
async def test_timeouts_still_get_one_retry(sleeps, monkeypatch):
    from backend import config
    from backend.orchestrator.providers.groq_provider import GroqTimeoutError

    monkeypatch.setattr(config, "LLM_RATE_LIMIT_MAX_RETRIES", 3)
    provider = Scripted(GroqTimeoutError("t"), GroqTimeoutError("t"))
    with pytest.raises(GroqTimeoutError):
        await _chat_with_retry(provider, [], [])
    assert provider.calls == 2


def test_setting_default_and_validation(monkeypatch):
    import importlib

    from backend import config

    assert config.LLM_RATE_LIMIT_MAX_RETRIES == 3
    monkeypatch.setenv("LLM_RATE_LIMIT_MAX_RETRIES", "-1")
    with pytest.raises(ValueError):
        importlib.reload(config)
    monkeypatch.delenv("LLM_RATE_LIMIT_MAX_RETRIES")
    importlib.reload(config)


def test_env_example_documents_the_setting():
    text = (Path(__file__).resolve().parents[2] / ".env.example").read_text("utf-8")
    assert "LLM_RATE_LIMIT_MAX_RETRIES=3" in text


@pytest.mark.parametrize("value, expected", [("10", 10.5), (None, 2.0), ("abc", 2.0), ("31", None), ("30", 30.5)])
def test_retry_wait_rules(value, expected):
    assert _retry_wait(GroqRateLimitError("x", retry_after=value)) == expected


# ---------------------------------------------------------------------------
# HTTP 413: a single request over the model's size limit
# ---------------------------------------------------------------------------

def test_413_error_says_why_without_leaking_anything():
    from backend.orchestrator.providers.groq_provider import GroqAPIError

    body = json.dumps({"error": {
        "message": "Request too large for model `openai/gpt-oss-20b` on tokens per minute "
                   "(TPM): Limit 8000, Requested 9100, please reduce your message size " + "x" * 400,
        "type": "tokens", "code": "rate_limit_exceeded"}})
    provider = _provider(lambda request: httpx.Response(413, text=body))
    with pytest.raises(GroqAPIError) as caught:
        asyncio.run(_call(provider))
    assert caught.value.status_code == 413
    assert "Request too large" in str(caught.value) and "Requested 9100" in str(caught.value)
    assert len(str(caught.value)) < 400
    assert "test-api-key" not in str(caught.value)


def test_413_without_a_readable_body_is_still_reported():
    from backend.orchestrator.providers.groq_provider import GroqAPIError

    provider = _provider(lambda request: httpx.Response(413, text="not json"))
    with pytest.raises(GroqAPIError) as caught:
        asyncio.run(_call(provider))
    assert str(caught.value).startswith("Groq API returned HTTP 413")


@pytest.mark.asyncio
async def test_413_is_not_retried(sleeps):
    from backend.orchestrator.providers.groq_provider import GroqAPIError

    provider = Scripted(GroqAPIError(413, "too large"))
    with pytest.raises(GroqAPIError):
        await _chat_with_retry(provider, [], [])
    assert provider.calls == 1 and sleeps == []
