"""Single-turn private replay. No ingestion, database, search or conversation writes."""

from __future__ import annotations

import hashlib
import json
import math
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi.encoders import jsonable_encoder
from pydantic import TypeAdapter

from app.cli.rag_journey import DEFAULT_ARTIFACT_ROOT, JourneyError
from app.composition.evaluation import GroundedEvaluationAnswerAdapter, _EvaluationMessageRetrieval
from app.core.config import ResponseMode, get_settings
from app.modules.conversations import turn_resolution
from app.modules.conversations.ports import ContextRetrievalResult
from app.modules.conversations.schemas.message import MessageSendRequest
from app.platform.config.project_ai import (
    EffectiveConfigResolution,
    apply_effective_ai_config,
    stable_hash,
)
from app.platform.providers.implementations.llm_factory import create_llm_provider


class _FrozenRetrieval(_EvaluationMessageRetrieval):
    def __init__(self, packet: dict[str, Any], project: uuid.UUID) -> None:
        super().__init__(None, [], {})
        self.supports_preceding_ids = "preceding_ids" in packet
        self.scope = packet["scope"]
        self.lookup = packet["retrieval_args"]
        self.initial = TypeAdapter(ContextRetrievalResult).validate_python(packet["retrieval"])
        self.supplement = (
            TypeAdapter(ContextRetrievalResult).validate_python(packet["supplement"])
            if "supplement" in packet
            else None
        )
        self.supplement_args = packet.get("supplement_args")
        if self.supplement and any(c.project_id != project for c in self.supplement.chunks):
            raise JourneyError("Frozen supplement project mismatch")
        self.anchors = {c.chunk_id for c in self.initial.chunks}
        self.previous = TypeAdapter(dict[uuid.UUID, uuid.UUID]).validate_python(
            packet.get("preceding_ids", {})
        )
        self.exact = TypeAdapter(ContextRetrievalResult).validate_python(packet["exact"])
        self.missing = [] if "preceding_ids" in packet else ["preceding_ids"]
        self.build = self.initial.diagnostics["index_build_id"]
        if (
            any(
                self.initial.diagnostics[key] != self.exact.diagnostics.get(key)
                for key in (
                    "index_build_id",
                    "configuration_hash",
                    "source_metadata_generation",
                    "reference_date",
                )
            )
            or self.build != self.scope["index_build_id"]
            or any(c.project_id != project for c in [*self.initial.chunks, *self.exact.chunks])
        ):
            raise JourneyError("Frozen project or build mismatch")

    def set_request_scope(self, scope: dict[str, Any]) -> None:
        # The search service fills in the build only after the first lookup.
        if (
            scope.get("index_build_id") not in (None, self.build)
            or {
                **scope,
                "index_build_id": self.build,
            }
            != self.scope
        ):
            raise JourneyError("Frozen request scope mismatch")

    def _check_lookup(self, args: dict[str, Any]) -> None:
        if any(
            jsonable_encoder(args.get(key)) != self.lookup.get(key)
            for key in ("query", "document_id", "metadata_filter", "as_of")
        ):
            raise JourneyError("Frozen query or filters changed")

    def _check_anchors(self, ids: list[uuid.UUID], build: str) -> None:
        if build != self.build:
            raise JourneyError("Frozen predecessor build mismatch")
        if not self.anchors.issuperset(ids):
            self.missing.append("uncaptured_anchor")

    async def preceding_indexed_ids(
        self, chunk_ids: list[uuid.UUID], *, index_build_id: str
    ) -> dict[uuid.UUID, uuid.UUID]:
        self._check_anchors(chunk_ids, index_build_id)
        return {i: self.previous[i] for i in chunk_ids if i in self.anchors and i in self.previous}

    async def retrieve(self, **kwargs: Any) -> ContextRetrievalResult:
        if (
            self.used_initial
            and self.supplement
            and jsonable_encoder(kwargs) == self.supplement_args
        ):
            result, self.supplement = self.supplement, None
            return result
        if self.used_initial or kwargs.get("adjacent_to") or kwargs.get("cited_chunk_ids"):
            self.missing.append("recovery")
            return ContextRetrievalResult(
                chunks=[], diagnostics={"skipped_reason": "lookup_not_captured"}
            )
        self._check_lookup(kwargs)
        if kwargs["top_k"] != self.lookup["top_k"] or kwargs.get("request_scope"):
            raise JourneyError("Frozen retrieval settings changed")
        return await super().retrieve(**kwargs)

    async def retrieve_exact(self, **kwargs: Any) -> ContextRetrievalResult:
        self._check_lookup(kwargs)
        ids = kwargs["chunk_ids"]
        by_id = {c.chunk_id: c for c in self.exact.chunks}
        if any(i not in by_id for i in ids):
            self.missing.append("exact")
        return ContextRetrievalResult(
            chunks=[by_id[i] for i in ids if i in by_id], diagnostics=dict(self.exact.diagnostics)
        )


async def run_frozen(path: Path, case: str, budget: float) -> Path:
    root = DEFAULT_ARTIFACT_ROOT.parent / "codex-runs"
    path = path.resolve()  # noqa: ASYNC240 - one local CLI invocation
    if not path.is_relative_to(root) or not math.isfinite(budget) or budget <= 0:
        raise JourneyError("Use a packet under artifacts/codex-runs and a finite positive budget")
    raw = path.read_bytes()
    try:
        packet = json.loads(raw)
        config = EffectiveConfigResolution.model_validate(packet["config"])
        policy = config.configuration
        project = uuid.UUID(packet["project_id"])
        retrieval = _FrozenRetrieval(packet, project)
        request = MessageSendRequest.model_validate(packet["request"])
        reference = datetime.fromisoformat(packet["scope"]["current_reference_time"])
        message_ids = {
            uuid.UUID(f["message_id"])
            for f in packet["scope"].get("stipulated_facts", [])
            if f.get("message_id")
        }
        if (
            packet["case"] != case
            or request.preview_index_build_id is not None
            or request.content != packet["retrieval_args"]["query"]
            or config.configuration_hash != stable_hash(policy.model_dump(mode="json"))
            or config.configuration_hash != retrieval.initial.diagnostics["configuration_hash"]
        ):
            raise JourneyError("Frozen case, query or configuration mismatch")
    except (KeyError, TypeError, ValueError):
        raise JourneyError("Invalid frozen retrieval packet") from None

    settings = apply_effective_ai_config(get_settings(), config)
    if settings.query_translation.enabled:
        raise JourneyError("Frozen mode requires translation off")
    settings.chat.response_mode = ResponseMode.INDEXED_ONLY
    provider = create_llm_provider(settings)
    # Limit estimates to the deployment with known evaluation rates. Reserve the
    # entire input window and requested output before each HTTP dispatch.
    if (provider.provider_name, provider.model_name) != ("openai", "gpt-6-luna"):
        raise JourneyError("No frozen evaluation prices for this deployment")
    generate = provider.generate
    calls: list[dict[str, Any]] = []
    report: dict[str, Any] = {
        "case": case,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "calls": calls,
        "missing_lookups": retrieval.missing,
    }

    async def capture(messages: Any, **options: Any) -> Any:
        nonlocal budget
        reserve = (
            settings.llm.context_window_tokens * 0.10 + options["max_tokens"] * 0.50
        ) / 1_000_000
        if budget < reserve:
            raise JourneyError("Frozen LLM estimate limit reached")
        budget -= reserve
        contract = options.get("output_contract")
        entry: dict[str, Any] = {
            "contract": contract.name if contract else None,
            "messages": messages,
        }
        entry["max_tokens"] = options["max_tokens"]
        entry["context_window"] = settings.llm.context_window_tokens
        describe = getattr(provider, "request_provenance", None)
        if callable(describe):
            entry["provider"] = describe(contract, options["max_tokens"])
        calls.append(entry)
        started = time.perf_counter()
        try:
            result = await generate(messages, **options)
        finally:
            entry["elapsed_ms"] = round((time.perf_counter() - started) * 1000)
        entry.update(content=result.content, usage=result.usage, finish=result.finish_reason)
        return result

    adapter = GroundedEvaluationAnswerAdapter(
        settings=settings,
        llm=provider,
        project_id=project,
        domain_instructions=policy.domain_instructions,
        prompt_profile=policy.prompt_profile,
        evidence_approach=policy.evidence_approach,
    )
    output = path.with_suffix(f".{uuid.uuid4().hex[:10]}.private.json")
    with (
        output.open("x", encoding="utf8") as stream,
        patch.object(provider, "generate", capture),
        patch.object(turn_resolution, "utc_reference_datetime", return_value=reference),
    ):
        try:
            report["result"] = await adapter.answer_for_case(
                profile="frozen",
                request=request,
                hits=[],
                provenance=retrieval.initial.diagnostics,
                execution_retrieval=retrieval,
                current_message_id=next(iter(message_ids), None),
            )
            diagnostic = report["result"].operator_diagnostic
            report["checkpoints"] = {
                "supplied": [c.chunk_id for c in retrieval.initial.chunks],
                "selected": report["result"].selected_chunk_ids,
                "rejected": diagnostic.get("rejected_attempts", []),
                "calculation": diagnostic.get("calculations", {}),
                "publication": diagnostic.get("publication_rejections", []),
                "delivered": [c.get("assertion_id") for c in report["result"].claims],
            }
        finally:
            json.dump(jsonable_encoder(report), stream, ensure_ascii=False)
    return output
