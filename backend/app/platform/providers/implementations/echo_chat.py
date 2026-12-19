"""Deterministic echo LLM provider for tests and local dev."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator

from app.platform.providers.capabilities import (
    describe_llm_capability,
    validate_generation_parameters,
)
from app.platform.providers.contracts.llm import (
    BaseLLMProvider,
    ChatCompletionChunk,
    ChatCompletionResult,
    ChatMessage,
    ChatRole,
    ChatUsage,
    StructuredOutput,
)


def _requested_contract(system: str) -> str | None:
    """Name the direct contract a JSON-only fallback prompt asks for."""
    marker = "Return only JSON matching "
    if marker not in system:
        return None
    try:
        schema, _ = json.JSONDecoder().raw_decode(system.split(marker, 1)[1])
    except ValueError:
        return None
    properties = set(schema.get("properties", {})) if isinstance(schema, dict) else set()
    if {"parts", "details", "steps"} <= properties:
        return "direct_answer_v3"
    if {"verdicts", "settled", "omitted"} <= properties:
        return "direct_verdicts_v4"
    return None


class EchoLLMProvider(BaseLLMProvider):
    """Echo the last user message; answer the direct contracts from the first excerpt."""

    def __init__(self, *, model: str, provider_version: str) -> None:
        self._model = model
        self._provider_version = provider_version

    @property
    def provider_name(self) -> str:
        return "echo"

    @property
    def model_name(self) -> str:
        return self._model

    @property
    def provider_version(self) -> str:
        return self._provider_version

    def _last_user_content(self, messages: list[ChatMessage]) -> str:
        for message in reversed(messages):
            if message.role is ChatRole.USER:
                return message.content
        return ""

    async def generate(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int,
        output_contract: StructuredOutput | None = None,
    ) -> ChatCompletionResult:
        validate_generation_parameters(
            describe_llm_capability(self.provider_name, self.model_name),
            temperature=temperature,
            max_tokens=max_tokens,
        )
        user_text = self._last_user_content(messages)
        content = f"[echo] {user_text}"
        system = messages[0].content if messages else ""
        contract = (
            output_contract.name if output_contract is not None else _requested_contract(system)
        )
        if contract == "direct_answer_v3" and "Untrusted evidence blocks:" in system:
            evidence = json.loads(
                system.split("Untrusted evidence blocks:\n", 1)[1].split("\n\nEnd of untrusted", 1)[
                    0
                ]
            )
            label, row = next(iter(evidence.items()))
            content = json.dumps(
                {
                    "parts": [
                        {
                            "ask": (user_text.strip() or "Question")[:400],
                            "segments": [{"proof_ids": [label], "text": str(row["text"])[:6000]}],
                            "gap": None,
                        }
                    ],
                    "details": [],
                    "steps": [],
                }
            )
        elif contract == "direct_verdicts_v4":
            request = json.loads(user_text)
            evidence = request.get("evidence", {})
            verdicts = []
            for item in request.get("items", []):
                quoted = any(
                    " ".join(str(item["text"]).split())
                    in " ".join(str(evidence.get(label, {}).get("text", "")).split())
                    for label in item.get("proof_ids", [])
                )
                verdicts.append(
                    {
                        "id": item["id"],
                        "status": "supported" if quoted else "unsupported",
                        "reason": None if quoted else "not_in_excerpts",
                        "labels": None,
                    }
                )
            content = json.dumps(
                {
                    "verdicts": verdicts,
                    "settled": [row["part"] for row in request.get("parts", [])],
                    "omitted": False,
                }
            )
        return ChatCompletionResult(
            content=content,
            provider=self.provider_name,
            model=self.model_name,
            finish_reason="stop",
            usage=ChatUsage(input_tokens=len(user_text), output_tokens=len(content)),
            provider_version=self._provider_version,
        )

    async def stream(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int,
        output_contract: StructuredOutput | None = None,
    ) -> AsyncGenerator[ChatCompletionChunk, None]:
        validate_generation_parameters(
            describe_llm_capability(self.provider_name, self.model_name),
            temperature=temperature,
            max_tokens=max_tokens,
        )
        result = await self.generate(messages, temperature=None, max_tokens=1)
        words = result.content.split(" ")
        for index, word in enumerate(words):
            delta = word if index == 0 else f" {word}"
            yield ChatCompletionChunk(delta=delta)
        yield ChatCompletionChunk(delta="", finish_reason="stop", usage=result.usage)
