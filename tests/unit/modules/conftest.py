"""Let prose-returning LLM stubs exercise the one direct pipeline.

Production drafts through ``direct_answer_v3`` and verifies through ``direct_verdicts_v4``. Many
unit stubs only return a sentence such as ``"Refunds are available. [1]"``. These two shims turn
such prose into the envelope and verdict shapes a real provider returns, so a test can keep
writing the answer it wants. A reply that already is JSON passes through unchanged.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace

import pytest

from app.modules.conversations.services import message_execution_runner_service as runner
from app.platform.providers.contracts import llm as llm_contracts

_MARKER = re.compile(r"\s*\[(\d+)\]")
_SENTENCE = re.compile(r"(?<=[.!?\u0964\]])\s+(?!\[\d+\])")


def _prose_envelope(content: str) -> str:
    segments = []
    for sentence in _SENTENCE.split(content.strip()):
        labels = [f"E{n}" for n in dict.fromkeys(_MARKER.findall(sentence))]
        text = _MARKER.sub("", sentence).strip()
        if text:
            segments.append({"proof_ids": labels, "text": text})
    return json.dumps(
        {
            "parts": [{"ask": "Question", "segments": segments, "gap": None}],
            "details": [],
            "steps": [],
        }
    )


def _is_json_object(content: str) -> bool:
    # Malformed or truncated JSON must reach the parser unchanged; only plain prose is wrapped.
    return content.lstrip().startswith(("{", "["))


def _echo_verdicts(request_text: str) -> str:
    request = json.loads(request_text)
    evidence = request.get("evidence", {})
    verdicts = []
    for item in request.get("items", []):
        text = " ".join(str(item["text"]).split())
        quoted = any(
            text in " ".join(str(evidence.get(label, {}).get("text", "")).split())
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
    return json.dumps(
        {
            "verdicts": verdicts,
            "settled": [row["part"] for row in request.get("parts", [])],
            "omitted": False,
        }
    )


@pytest.fixture(autouse=True)
def prose_stubs_use_direct_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    original_parse = runner.parse_direct_draft
    original_structured = llm_contracts.BaseLLMProvider.generate_structured

    def parse(content, chunks, *, finish_reason=None):
        if not _is_json_object(content):
            content = _prose_envelope(content)
        return original_parse(content, chunks, finish_reason=finish_reason)

    async def structured(self, messages, *, output_contract, temperature=None, max_tokens):
        result = await original_structured(
            self,
            messages,
            output_contract=output_contract,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        if output_contract.name == "direct_verdicts_v4" and not _is_json_object(result.content):
            user = next(m for m in reversed(messages) if m.role.value == "user")
            return replace(result, content=_echo_verdicts(user.content))
        return result

    monkeypatch.setattr(runner, "parse_direct_draft", parse)
    monkeypatch.setattr(llm_contracts.BaseLLMProvider, "generate_structured", structured)
