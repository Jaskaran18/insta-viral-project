"""Thin wrapper around the official Anthropic SDK for structured JSON output.

* Model defaults to ``claude-opus-5-5`` (override with CLAUDE_MODEL).
* Uses structured outputs (``output_config.format`` json_schema) so the
  response is guaranteed to match our schema, then validates with Pydantic.
* Server-side refusal fallback is enabled (beta ``server-side-fallback``,
  ``fallbacks="default"``); refusals are surfaced as ``ClaudeRefusal``.
* The SDK retries transient errors itself (max_retries).
"""
from __future__ import annotations

import json
from typing import Any, TypeVar

from pydantic import BaseModel

from app.core.config import Settings, get_settings
from app.core.logging import get_logger

log = get_logger("claude")
T = TypeVar("T", bound=BaseModel)


class ClaudeUnavailable(RuntimeError):
    pass


class ClaudeRefusal(RuntimeError):
    pass


def _strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Pydantic JSON schema -> strict schema (additionalProperties false,
    every property required) as structured outputs expects."""
    schema = model.model_json_schema()

    def fix(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object" and "properties" in node:
                node["additionalProperties"] = False
                node["required"] = list(node["properties"].keys())
            for key in ("title", "default"):
                node.pop(key, None)
            for v in node.values():
                fix(v)
        elif isinstance(node, list):
            for v in node:
                fix(v)
    fix(schema)
    return schema


class ClaudeClient:
    def __init__(self, *, settings: Settings | None = None, client: Any | None = None) -> None:
        self.settings = settings or get_settings()
        if client is not None:
            self._client = client
        else:
            if not self.settings.claude_enabled:
                raise ClaudeUnavailable("ANTHROPIC_API_KEY is not set")
            import anthropic
            self._client = anthropic.Anthropic(api_key=self.settings.anthropic_api_key, max_retries=3)

    def generate(self, system: str, prompt: str, output_model: type[T], *, max_tokens: int = 16000) -> T:
        response = self._client.beta.messages.create(
            model=self.settings.claude_model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": prompt}],
            output_config={
                "effort": self.settings.claude_effort,
                "format": {"type": "json_schema", "schema": _strict_schema(output_model)},
            },
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        if response.stop_reason == "refusal":
            details = getattr(response, "stop_details", None)
            raise ClaudeRefusal(f"Claude declined: {getattr(details, 'category', None)}")
        if response.stop_reason == "max_tokens":
            raise RuntimeError("Claude output truncated (max_tokens)")
        text = "".join(b.text for b in response.content if getattr(b, "type", None) == "text")
        log.info("claude generation", extra={"model": getattr(response, "model", None),
                                             "output_tokens": getattr(response.usage, "output_tokens", None)})
        return output_model.model_validate(json.loads(text))
