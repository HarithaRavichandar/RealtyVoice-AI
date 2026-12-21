
"""Groq Chat Completions provider using asynchronous HTTP requests."""

from __future__ import annotations

import json
import logging
from typing import Any, Optional, Sequence

import httpx

from ...config import (
    GROQ_API_KEY,
    GROQ_BASE_URL,
    GROQ_MODEL,
    GROQ_TIMEOUT_SECONDS,
)
from .failures import FailureKind, is_quota_response, retry_after_seconds
from .base import (
    BaseLLMProvider,
    Message,
    ProviderResponse,
    ToolCall,
    ToolDefinition,
)

def _provider_error_text(response: httpx.Response, limit: int = 300) -> str:
    """The provider's error message, shortened. Empty if there is none."""
    try:
        body = response.json()
        message = body["error"]["message"]
    except (ValueError, KeyError, TypeError):
        return ""
    return str(message)[:limit] if isinstance(message, str) else ""



logger = logging.getLogger(__name__)


def compact_schema(schema: Any, *, root: bool = True) -> Any:
    """Drop generator boilerplate from a JSON schema without changing its meaning.

    Removes ``title`` keys, a ``default`` of null, regex ``pattern`` strings and
    the schema-level docstring description. Property names, types, enums,
    ``required`` and per-property descriptions are untouched. Every request
    carries every tool definition, so this saves a lot of tokens.
    """
    if isinstance(schema, list):
        return [compact_schema(item, root=False) for item in schema]
    if not isinstance(schema, dict):
        return schema
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key in ("title", "pattern"):
            continue
        if key == "default" and value is None:
            continue
        if key == "description" and root:
            continue
        if key == "properties" and isinstance(value, dict):
            # Property NAMES are data here, even one called "title".
            out[key] = {name: compact_schema(sub, root=False) for name, sub in value.items()}
        else:
            out[key] = compact_schema(value, root=False)
    return out

class GroqProviderError(RuntimeError):
    """Base exception for Groq provider failures."""

    failure_kind = FailureKind.PROVIDER_ERROR

class GroqAuthenticationError(GroqProviderError):
    """Raised when Groq rejects the API credentials."""

    failure_kind = FailureKind.AUTH_FAILURE

class GroqNetworkError(GroqProviderError):
    """Raised when the Groq API cannot be reached."""

    failure_kind = FailureKind.NETWORK_ERROR

class GroqRateLimitError(GroqProviderError):
    """Raised when Groq rate limits the request."""

    failure_kind = FailureKind.RATE_LIMITED

    def __init__(
        self,
        message: str,
        retry_after: Optional[str] = None,
        limit_type: Optional[str] = None,
    ):
        super().__init__(message)
        self.retry_after = retry_after
        self.limit_type = limit_type

class GroqQuotaExceededError(GroqRateLimitError):
    """Raised when the Groq plan or credit limit is used up (do not retry)."""

    failure_kind = FailureKind.QUOTA_EXCEEDED

class GroqTimeoutError(GroqProviderError):
    """Raised when a Groq request times out."""

    failure_kind = FailureKind.TIMEOUT

class GroqAPIError(GroqProviderError):
    """Raised when Groq returns an unsuccessful HTTP response."""

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


class GroqPayloadTooLargeError(GroqAPIError):
    """Raised when Groq rejects the request as too large (HTTP 413)."""

    def __init__(self, message: str):
        super().__init__(413, message)

class GroqResponseError(GroqProviderError):
    """Raised when Groq returns an unexpected response structure."""

    failure_kind = FailureKind.INVALID_RESPONSE

class GroqProvider(BaseLLMProvider):
    """Asynchronous provider for Groq's OpenAI-compatible Chat API."""

    _SUPPORTED_OPTIONS = {
        "max_completion_tokens",
        "temperature",
        "top_p",
        "stop",
        "seed",
        "reasoning_effort",
        "tool_choice",
        "response_format",
        "user",
        "frequency_penalty",
        "presence_penalty",
    }

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        timeout: Optional[float] = None,
        client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        resolved_key = api_key if api_key is not None else GROQ_API_KEY

        if not resolved_key or not resolved_key.strip():
            raise ValueError("GROQ_API_KEY is required to initialize GroqProvider")

        self.api_key = resolved_key.strip()
        self.model = model or GROQ_MODEL
        self.base_url = (base_url or GROQ_BASE_URL).rstrip("/")
        self.timeout = timeout if timeout is not None else GROQ_TIMEOUT_SECONDS

        if self.timeout <= 0:
            raise ValueError("Groq timeout must be greater than zero")

        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=self.timeout)

    async def aclose(self) -> None:
        """Close the HTTP client if this provider created it."""
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> "GroqProvider":
        return self

    async def __aexit__(self, exc_type, exc_value, traceback) -> None:
        await self.aclose()

    @staticmethod
    def _serialize_message(message: Message) -> dict[str, Any]:
        """Convert a provider-independent message to API format."""
        role = getattr(message.role, "value", message.role)

        if role not in {"system", "user", "assistant", "tool"}:
            raise ValueError(f"Unsupported message role: {role!r}")

        result: dict[str, Any] = {
            "role": role,
            "content": message.content,
        }

        if message.name is not None:
            result["name"] = message.name

        if message.tool_call_id is not None:
            result["tool_call_id"] = message.tool_call_id

        if message.tool_calls:
            if role != "assistant":
                raise ValueError("Tool calls can only be attached to assistant messages")

            result["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.function_name,
                        "arguments": json.dumps(call.arguments),
                    },
                }
                for call in message.tool_calls
            ]

        return result

    @staticmethod
    def _serialize_tool(tool: ToolDefinition) -> dict[str, Any]:
        """Convert a tool definition to Groq function-tool format."""
        return {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": compact_schema(tool.parameters),
            },
        }

    @staticmethod
    def _parse_tool_calls(raw_tool_calls: Any) -> list[ToolCall]:
        """Parse and validate tool calls returned by Groq."""
        if raw_tool_calls is None:
            return []

        if not isinstance(raw_tool_calls, list):
            raise GroqResponseError("Groq tool_calls must be a list")

        parsed_calls = []

        for item in raw_tool_calls:
            try:
                call_id = item["id"]
                function = item["function"]
                function_name = function["name"]
                raw_arguments = function["arguments"]

                if not isinstance(call_id, str) or not call_id:
                    raise ValueError("Tool call ID is missing")

                if not isinstance(function_name, str) or not function_name:
                    raise ValueError("Tool function name is missing")

                if isinstance(raw_arguments, str):
                    arguments = json.loads(raw_arguments)
                else:
                    arguments = raw_arguments

                if not isinstance(arguments, dict):
                    raise ValueError("Tool arguments must be a JSON object")

                parsed_calls.append(
                    ToolCall(
                        id=call_id,
                        function_name=function_name,
                        arguments=arguments,
                    )
                )

            except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
                raise GroqResponseError(
                    "Groq returned an invalid tool call"
                ) from exc

        return parsed_calls

    @classmethod
    def _parse_response(cls, data: Any) -> ProviderResponse:
        """Convert a Groq completion response into ProviderResponse."""
        if not isinstance(data, dict):
            raise GroqResponseError("Groq response must be a JSON object")

        try:
            choices = data["choices"]

            if not isinstance(choices, list) or not choices:
                raise ValueError("Response has no choices")

            choice = choices[0]
            message = choice["message"]

            if not isinstance(message, dict):
                raise ValueError("Response message must be an object")

            content = message.get("content")

            if content is not None and not isinstance(content, str):
                raise ValueError("Assistant content must be a string or null")

            tool_calls = cls._parse_tool_calls(message.get("tool_calls"))

            return ProviderResponse(
                content=content,
                tool_calls=tool_calls,
                finish_reason=choice.get("finish_reason"),
            )

        except (KeyError, TypeError, ValueError) as exc:
            raise GroqResponseError(
                "Groq returned an invalid chat completion response"
            ) from exc

    async def chat_completion(
        self,
        messages: Sequence[Message],
        tools: Optional[Sequence[ToolDefinition]] = None,
        **kwargs: Any,
    ) -> ProviderResponse:
        """Request a completion and normalize the response."""
        if not messages:
            raise ValueError("At least one message is required")

        unsupported = set(kwargs) - self._SUPPORTED_OPTIONS
        if unsupported:
            names = ", ".join(sorted(unsupported))
            raise ValueError(f"Unsupported Groq request options: {names}")

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                self._serialize_message(message) for message in messages
            ],
            "stream": False,
        }

        if tools:
            payload["tools"] = [
                self._serialize_tool(tool) for tool in tools
            ]
            # GPT-OSS-20B does not support parallel tool calls.
            payload["parallel_tool_calls"] = False

        payload.update(kwargs)

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        try:
            response = await self._client.post(
                f"{self.base_url}/chat/completions",
                headers=headers,
                json=payload,
            )

        except httpx.TimeoutException as exc:
            raise GroqTimeoutError("Groq request timed out") from exc

        except httpx.RequestError as exc:
            raise GroqNetworkError("Unable to connect to Groq API") from exc

        if response.status_code in (401, 403):
            raise GroqAuthenticationError(
                "Groq rejected the API credentials"
            )

        if is_quota_response(response.status_code, response.text):
            raise GroqQuotaExceededError(
                "Groq usage quota exceeded",
                retry_after=retry_after_seconds(response.headers, response.text),
            )

        if response.status_code == 429:
            body_lower = (response.text or "").lower()
            limit_type: Optional[str] = None
            if (
                "tokens per minute" in body_lower
                or "(tpm)" in body_lower
                or response.headers.get("x-ratelimit-remaining-tokens") == "0"
            ):
                limit_type = "tokens"
            elif (
                "requests per minute" in body_lower
                or "(rpm)" in body_lower
                or response.headers.get("x-ratelimit-remaining-requests") == "0"
            ):
                limit_type = "requests"
            raise GroqRateLimitError(
                "Groq API rate limit exceeded",
                retry_after=retry_after_seconds(response.headers, response.text),
                limit_type=limit_type,
            )

        if response.is_error:
            if response.status_code == 413:
                # "Request too large": log sanitized size metadata only.
                payload_chars = len(json.dumps(payload, separators=(",", ":")))
                logger.warning(
                    "Groq API HTTP 413 Payload Too Large (messages=%d, payload_chars=%d, tools=%d)",
                    len(messages),
                    payload_chars,
                    len(tools or []),
                )
                detail = f": {_provider_error_text(response)}"
                raise GroqPayloadTooLargeError(
                    f"Groq API returned HTTP 413{detail}",
                )
            raise GroqAPIError(
                response.status_code,
                f"Groq API returned HTTP {response.status_code}",
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise GroqResponseError(
                "Groq returned invalid JSON"
            ) from exc

        self._log_usage(response, data)
        return self._parse_response(data)

    @staticmethod
    def _log_usage(response: Any, data: Any) -> None:
        """Log token counts and the remaining allowance. Never any content."""
        try:
            usage = data.get("usage") if isinstance(data, dict) else None
            usage = usage if isinstance(usage, dict) else {}
            details = usage.get("prompt_tokens_details")
            cached = details.get("cached_tokens") if isinstance(details, dict) else None
            headers = getattr(response, "headers", {}) or {}
            logger.info(
                "Groq tokens: prompt=%s completion=%s cached=%s "
                "remaining_tokens_this_minute=%s remaining_requests_today=%s",
                usage.get("prompt_tokens"),
                usage.get("completion_tokens"),
                cached,
                headers.get("x-ratelimit-remaining-tokens"),
                headers.get("x-ratelimit-remaining-requests"),
            )
        except Exception:  # logging must never break a reply
            pass