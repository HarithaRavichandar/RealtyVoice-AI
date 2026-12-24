# -*- coding: utf-8 -*-
"""Google Gemini LLM provider implementation using the official google-genai SDK."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import Any, Optional, Sequence

from google import genai
from google.genai import types

from backend import config as app_config
from .base import (
    BaseLLMProvider,
    Message,
    MessageRole,
    ProviderResponse,
    ToolCall,
    ToolDefinition,
)

logger = logging.getLogger(__name__)


class GeminiProviderError(RuntimeError):
    """Error raised by GeminiProvider with HTTP status / category metadata."""

    def __init__(
        self,
        message: str,
        *,
        status_code: Optional[int] = None,
        category: str = "provider_error",
        retry_after: Optional[float] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.category = category
        self.retry_after = retry_after


def _sanitize_schema_for_gemini(schema: Any) -> Any:
    """Recursively strip JSON-schema keys unsupported by Gemini FunctionDeclaration."""
    if isinstance(schema, list):
        return [_sanitize_schema_for_gemini(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    cleaned: dict[str, Any] = {}
    for k, v in schema.items():
        if k in {"additionalProperties", "$schema", "title", "default"}:
            continue
        cleaned[k] = _sanitize_schema_for_gemini(v)
    return cleaned


class GeminiProvider(BaseLLMProvider):
    """Gemini provider backed by google-genai SDK."""

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        self.api_key = (api_key if api_key is not None else app_config.GEMINI_API_KEY).strip()
        if not self.api_key:
            raise GeminiProviderError(
                "GEMINI_API_KEY is not configured.",
                category="missing_credentials",
            )
        self.model = (model if model is not None else app_config.GEMINI_MODEL).strip() or "gemini-3.5-flash-lite"
        self.timeout_seconds = float(timeout_seconds)
        self._client = genai.Client(api_key=self.api_key)
        self.last_usage: Optional[dict[str, Any]] = None

    async def chat_completion(
        self,
        messages: Sequence[Message],
        tools: Optional[Sequence[ToolDefinition]] = None,
        **kwargs: Any,
    ) -> ProviderResponse:
        system_parts: list[str] = []
        contents: list[types.Content] = []

        for msg in messages:
            if msg.role == MessageRole.SYSTEM:
                if msg.content:
                    system_parts.append(msg.content)
            elif msg.role == MessageRole.USER:
                contents.append(
                    types.Content(
                        role="user",
                        parts=[types.Part.from_text(text=msg.content or "")],
                    )
                )
            elif msg.role == MessageRole.ASSISTANT:
                parts: list[types.Part] = []
                if msg.content:
                    parts.append(types.Part.from_text(text=msg.content))
                if msg.tool_calls:
                    has_all_sigs = all(bool(getattr(tc, "thought_signature", None)) for tc in msg.tool_calls)
                    if has_all_sigs:
                        for tc in msg.tool_calls:
                            parts.append(
                                types.Part(
                                    function_call=types.FunctionCall(
                                        name=tc.function_name,
                                        args=dict(tc.arguments or {}),
                                    ),
                                    thought_signature=tc.thought_signature,
                                )
                            )
                    else:
                        # Historical DB tool calls lack Gemini 3.x thought_signatures; pass as text summary.
                        summary = ", ".join(f"{tc.function_name}({tc.arguments})" for tc in msg.tool_calls)
                        parts.append(types.Part.from_text(text=f"[Prior tool call: {summary}]"))
                if parts:
                    contents.append(types.Content(role="model", parts=parts))
            elif msg.role == MessageRole.TOOL:
                # If the preceding model turn had no native function_call (historical unsigned tool), pass as text.
                prev_has_fc = bool(
                    contents
                    and contents[-1].role == "model"
                    and any(getattr(p, "function_call", None) is not None for p in (contents[-1].parts or []))
                )
                if prev_has_fc:
                    try:
                        parsed_resp = json.loads(msg.content) if isinstance(msg.content, str) else {"result": msg.content}
                        if not isinstance(parsed_resp, dict):
                            parsed_resp = {"result": parsed_resp}
                    except Exception:
                        parsed_resp = {"result": str(msg.content or "")}
                    contents.append(
                        types.Content(
                            role="user",
                            parts=[
                                types.Part.from_function_response(
                                    name=msg.name or "tool",
                                    response=parsed_resp,
                                )
                            ],
                        )
                    )
                else:
                    contents.append(
                        types.Content(
                            role="user",
                            parts=[types.Part.from_text(text=f"[Prior {msg.name or 'tool'} result: {str(msg.content or '')[:800]}]")],
                        )
                    )

        gemini_tools: Optional[list[types.Tool]] = None
        if tools:
            declarations = [
                types.FunctionDeclaration(
                    name=t.name,
                    description=t.description,
                    parameters=_sanitize_schema_for_gemini(t.parameters),
                )
                for t in tools
            ]
            gemini_tools = [types.Tool(function_declarations=declarations)]

        config_kwargs: dict[str, Any] = {}
        if system_parts:
            config_kwargs["system_instruction"] = "\n\n".join(system_parts)
        if gemini_tools:
            config_kwargs["tools"] = gemini_tools
        if "temperature" in kwargs and kwargs["temperature"] is not None:
            config_kwargs["temperature"] = kwargs["temperature"]
        if "max_tokens" in kwargs and kwargs["max_tokens"] is not None:
            config_kwargs["max_output_tokens"] = kwargs["max_tokens"]

        gen_config = types.GenerateContentConfig(**config_kwargs)

        def _sync_call():
            return self._client.models.generate_content(
                model=self.model,
                contents=contents,
                config=gen_config,
            )

        try:
            resp = await asyncio.wait_for(
                asyncio.to_thread(_sync_call),
                timeout=self.timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            raise GeminiProviderError(
                f"Gemini request timed out after {self.timeout_seconds}s",
                status_code=504,
                category="timeout",
            ) from exc
        except Exception as exc:
            msg_str = str(exc)
            low = msg_str.lower()
            status_code: Optional[int] = getattr(exc, "code", None) or getattr(exc, "status_code", None)
            if status_code == 429 or "429" in low or "quota" in low or "resource_exhausted" in low:
                raise GeminiProviderError(
                    msg_str,
                    status_code=429,
                    category="rate_limit",
                ) from exc
            if (isinstance(status_code, int) and 500 <= status_code < 600) or any(
                c in low for c in ("500", "502", "503", "504", "unavailable", "internal")
            ):
                raise GeminiProviderError(
                    msg_str,
                    status_code=status_code or 503,
                    category="upstream_5xx",
                ) from exc
            if any(c in low for c in ("connect", "network", "dns", "socket", "reset")):
                raise GeminiProviderError(
                    msg_str,
                    category="network_error",
                ) from exc
            raise GeminiProviderError(msg_str, status_code=status_code, category="provider_error") from exc

        usage_meta = getattr(resp, "usage_metadata", None)
        if usage_meta is not None:
            self.last_usage = {
                "prompt_tokens": getattr(usage_meta, "prompt_token_count", None),
                "completion_tokens": getattr(usage_meta, "candidates_token_count", None),
                "total_tokens": getattr(usage_meta, "total_token_count", None),
            }

        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        candidates = getattr(resp, "candidates", None) or []
        finish_reason = None
        if candidates:
            cand = candidates[0]
            finish_reason = str(getattr(cand, "finish_reason", "") or "") or None
            cand_content = getattr(cand, "content", None)
            for part in (getattr(cand_content, "parts", None) or []):
                fc = getattr(part, "function_call", None)
                if fc is not None and getattr(fc, "name", None):
                    tool_calls.append(
                        ToolCall(
                            id=f"gemini-tc-{uuid.uuid4().hex[:12]}",
                            function_name=str(fc.name),
                            arguments=dict(getattr(fc, "args", None) or {}),
                            thought_signature=getattr(part, "thought_signature", None),
                        )
                    )
                elif getattr(part, "text", None):
                    text_parts.append(str(part.text))

        return ProviderResponse(
            content="\n".join(text_parts) if text_parts else None,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
        )
