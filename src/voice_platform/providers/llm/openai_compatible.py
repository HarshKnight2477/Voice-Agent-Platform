"""LLMProvider for every service that copies OpenAI's chat completions API (OpenAI itself,
Google Gemini, Groq, Sarvam, most servers people run themselves).

Where they differ, the connection test found out what works and saved it in the service's
options: `reasoning_effort` is the least thinking the model accepts together with tools. A
model that can't stop thinking gets room for it on top of the length of the reply.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from typing import Any

import httpx

from voice_platform.connections.online import OnlineService, ServiceError, read_json
from voice_platform.runtime.llm import (
    LLMRequest,
    LLMRequestError,
    LLMResponse,
    LLMUnavailableError,
    Message,
    StopReason,
    ToolCall,
    Usage,
)
from voice_platform.shared.config import Settings
from voice_platform.shared.logging import get_logger

log = get_logger(__name__)

ROOM_TO_THINK = 800  # tokens
RETRY_AFTER = 0.4  # seconds
_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.S)
# These want the newer name for the longest reply; the others only know max_tokens.
_NEW_LIMIT_NAME = {"openai", "groq"}


class OpenAICompatibleLLMProvider:
    def __init__(
        self, service: OnlineService, settings: Settings, client: httpx.AsyncClient | None = None
    ) -> None:
        self.name = service.vendor
        self._service = service
        self._retries = settings.llm_max_retries
        self._client = client or service.client(settings.llm_timeout_seconds)
        self._path = "/v2/chat/completions" if service.style == "sarvam" else "/chat/completions"
        # Marks raw replies, so they are only ever sent back to the model that wrote them.
        self._mark = f"{service.vendor}:{service.model}"
        self.thought = False  # the model was seen thinking before it answered

    def _messages(self, request: LLMRequest) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        system = "\n\n".join(b.text for b in request.system)
        if system:
            out.append({"role": "system", "content": system})
        for m in request.messages:
            out.extend(self._convert(m))
        return out

    def _convert(self, m: Message) -> list[dict[str, Any]]:
        if m.role == "assistant":
            raw = m.provider_content
            if isinstance(raw, dict) and raw.get("from") == self._mark:
                return [dict(raw["message"])]
            msg: dict[str, Any] = {"role": "assistant", "content": m.text}
            if m.tool_calls:
                msg["tool_calls"] = [
                    {
                        "id": c.id,
                        "type": "function",
                        "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
                    }
                    for c in m.tool_calls
                ]
            return [msg]
        msgs = [
            {"role": "tool", "tool_call_id": r.call_id, "content": r.content}
            for r in m.tool_results
        ]
        if m.text or not m.tool_results:
            msgs.append({"role": "user", "content": m.text})
        return msgs

    def build_body(self, request: LLMRequest) -> dict[str, Any]:
        effort = self._service.options.get("reasoning_effort")
        thinks = self._service.options.get("thinks") or effort != "none"
        room = ROOM_TO_THINK if thinks else 0
        limit = "max_completion_tokens" if self._service.vendor in _NEW_LIMIT_NAME else "max_tokens"
        body: dict[str, Any] = {
            "model": self._service.model,
            "messages": self._messages(request),
            limit: request.max_output_tokens + room,
        }
        if effort:
            body["reasoning_effort"] = effort
        if request.tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.input_schema,
                    },
                }
                for t in request.tools
            ]
        return body

    async def complete(self, request: LLMRequest) -> LLMResponse:
        body = self.build_body(request)
        started = time.perf_counter()
        for attempt in range(self._retries + 1):
            try:
                r = await self._service.send(self._client, "POST", self._path, json=body)
                return self._parse(read_json(r), (time.perf_counter() - started) * 1000)
            except ServiceError as exc:
                if not exc.retryable:
                    log.error("llm.request_rejected", provider=self.name, status=exc.status)
                    raise LLMRequestError(str(exc)) from exc
                log.warning("llm.unavailable", provider=self.name, status=exc.status)
                # A timeout, or a service that stayed too busy, already used up the caller's
                # patience; don't wait for another.
                waited = "Timeout" in exc.detail or exc.trouble == "too_busy"
                if attempt == self._retries or waited:
                    raise LLMUnavailableError(str(exc)) from exc
                await asyncio.sleep(RETRY_AFTER)
            except (KeyError, IndexError, TypeError, ValueError, AttributeError) as exc:
                log.warning("llm.unreadable_answer", provider=self.name, error=type(exc).__name__)
                raise LLMUnavailableError("unreadable answer") from exc
        raise AssertionError("unreachable")

    def _parse(self, data: dict[str, Any], latency_ms: float) -> LLMResponse:
        choice = data["choices"][0]
        msg = choice["message"]
        calls: list[ToolCall] = []
        raw_calls: list[dict[str, Any]] = []
        for raw in msg.get("tool_calls") or []:
            fn = raw["function"]
            args = fn.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {"_unparseable": args[:200]}
            if not isinstance(args, dict):
                args = {"_unparseable": str(args)[:200]}
            call_id = raw.get("id") or f"call_{uuid.uuid4().hex[:12]}"
            calls.append(ToolCall(id=call_id, name=str(fn.get("name", "")), arguments=args))
            raw_calls.append({**raw, "id": call_id})
        finish = choice.get("finish_reason")
        usage = data.get("usage") or {}
        hidden = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
        if hidden or msg.get("reasoning_content") or msg.get("reasoning"):
            self.thought = True
        if calls:
            stop = StopReason.TOOL_USE
        elif finish == "length":
            stop = StopReason.MAX_TOKENS
        elif finish == "content_filter" or msg.get("refusal"):
            stop = StopReason.REFUSAL
        else:
            stop = StopReason.END
        # Kept as it came: some models (Gemini) want their tool calls back with the extra
        # fields they put on them.
        keep: dict[str, Any] = {"role": "assistant", "content": msg.get("content")}
        if raw_calls:
            keep["tool_calls"] = raw_calls
        return LLMResponse(
            text=_THINK_BLOCK.sub("", msg.get("content") or "").strip(),
            stop_reason=stop,
            tool_calls=tuple(calls),
            usage=usage_from(usage),
            model=str(data.get("model") or self._service.model),
            latency_ms=latency_ms,
            provider_content={"from": self._mark, "message": keep},
        )

    async def aclose(self) -> None:
        await self._client.aclose()


def usage_from(u: dict[str, Any]) -> Usage:
    """Tokens as they are billed. The services count cached tokens inside the input, and some
    count the model's thinking only in the total."""
    prompt = int(u.get("prompt_tokens") or 0)
    details = u.get("prompt_tokens_details") or {}
    cached = min(int(details.get("cached_tokens") or 0), prompt)
    written = min(int(details.get("cache_write_tokens") or 0), prompt - cached)
    total = int(u.get("total_tokens") or 0)
    return Usage(
        input_tokens=prompt - cached - written,
        output_tokens=max(int(u.get("completion_tokens") or 0), total - prompt),
        cache_read_tokens=cached,
        cache_write_tokens=written,
    )
