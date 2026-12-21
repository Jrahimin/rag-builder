"""One-call turn resolver over the conversation LLM provider."""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.modules.conversations.prompts.turn_resolution import (
    TURN_RESOLUTION_PROMPT_VERSION,
    build_turn_resolution_messages,
)
from app.modules.conversations.turn_resolution import (
    RESOLUTION_MAX_OUTPUT_TOKENS,
    RESOLUTION_TIMEOUT_SECONDS,
    TURN_RESOLUTION_VERSION,
    BindingKind,
    BindingOrigin,
    EffectiveRetrievalInputs,
    EffectiveSnapshot,
    FollowupMode,
    ReferenceBinding,
    SnapshotOrigin,
    TemporalIntent,
    TemporalIntentKind,
    TurnOutcome,
    TurnRelation,
    TurnResolution,
    TurnResolutionError,
    TurnResolutionInput,
    _literal_value_present,
    carried_period_scenario,
    effective_retrieval_inputs,
    fallback_resolution,
    linked_scenario,
    parse_iso_calendar_date,
    parse_resolver_json,
    referenced_message_ids,
    resolve_effective_as_of,
    validate_keeping_parts,
    validate_turn_resolution,
)
from app.platform.providers.contracts.llm import BaseLLMProvider, ChatUsage
from app.platform.providers.errors import ProviderError, ProviderTimeoutError


@dataclass(frozen=True, slots=True)
class ResolvedTurn:
    """Validated interpretation plus compact diagnostics for one chat turn."""

    resolution: TurnResolution
    snapshot: EffectiveSnapshot
    retrieval: EffectiveRetrievalInputs
    diagnostics: dict[str, Any]
    usage: ChatUsage | None
    latency_ms: int
    attempted: bool
    interpretation: str | None


def _retrieval_inputs(
    payload: TurnResolutionInput, resolution: TurnResolution, snapshot: EffectiveSnapshot
) -> EffectiveRetrievalInputs:
    return effective_retrieval_inputs(
        original_message=payload.current_message,
        original_scope=payload.original_scope,
        calendar_policy=payload.calendar_policy,
        request_filters=payload.request_filters,
        resolution=resolution,
        snapshot=snapshot,
    )


class TurnResolver:
    """Run at most one resolution call, then deterministic validation."""

    def __init__(
        self,
        llm: BaseLLMProvider,
        *,
        timeout_seconds: float,
        max_output_tokens: int,
    ) -> None:
        self._llm = llm
        self._timeout_seconds = max(0.0, min(timeout_seconds, RESOLUTION_TIMEOUT_SECONDS))
        self._max_output_tokens = max(1, min(max_output_tokens, RESOLUTION_MAX_OUTPUT_TOKENS))

    async def resolve(self, payload: TurnResolutionInput) -> ResolvedTurn:
        started = time.perf_counter()
        usage: ChatUsage | None = None
        provider = self._llm.provider_name
        model = self._llm.model_name
        try:
            async with asyncio.timeout(self._timeout_seconds):
                completion = await self._llm.generate(
                    build_turn_resolution_messages(payload),
                    temperature=None,
                    max_tokens=self._max_output_tokens,
                )
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            return self._fallback(
                payload,
                latency_ms=_elapsed_ms(started),
                failure_code="timeout",
                finish_reason="timeout",
                provider=provider,
                model=model,
            )
        except ProviderTimeoutError as exc:
            return self._fallback(
                payload,
                latency_ms=_elapsed_ms(started),
                failure_code="timeout",
                finish_reason="timeout",
                provider=exc.provider_name or provider,
                model=model,
            )
        except ProviderError as exc:
            return self._fallback(
                payload,
                latency_ms=_elapsed_ms(started),
                failure_code="provider_failure",
                finish_reason="error",
                provider=exc.provider_name or provider,
                model=model,
            )

        latency_ms = _elapsed_ms(started)
        usage = completion.usage
        provider = completion.provider or provider
        model = completion.model or model
        try:
            parsed = parse_resolver_json(completion.content)
        except TurnResolutionError as exc:
            return self._fallback(
                payload,
                latency_ms=latency_ms,
                failure_code=exc.code,
                failure_field=exc.field,
                finish_reason=completion.finish_reason,
                provider=provider,
                model=model,
                usage=usage,
            )
        try:
            validated, kept_after = validate_keeping_parts(parsed, payload)
            if validated.outcome is TurnOutcome.FALLBACK:
                return self._fallback(
                    payload,
                    latency_ms=latency_ms,
                    failure_code="unresolved",
                    finish_reason=completion.finish_reason,
                    provider=provider,
                    model=model,
                    usage=usage,
                )
            if validated.outcome is TurnOutcome.STANDALONE and payload.history:
                # A standalone question may keep its own validated literals, but
                # cannot adopt bindings from unrelated earlier messages.
                current_bindings = [
                    binding
                    for binding in validated.active_bindings
                    if binding.origin
                    in {BindingOrigin.USER_LITERAL, BindingOrigin.USER_ADOPTED_ASSISTANT}
                    and any(
                        reference.message_id == payload.current_message_id
                        and reference.field == "content"
                        and _literal_value_present(
                            binding.active_value, reference.excerpt or payload.current_message
                        )
                        for reference in binding.references
                    )
                ]
                validated = TurnResolution(
                    outcome=TurnOutcome.STANDALONE,
                    relation=TurnRelation.STANDALONE,
                    effective_question=payload.current_message,
                    reason=validated.reason,
                    active_bindings=current_bindings,
                    temporal_intent=(
                        validated.temporal_intent
                        if _current_temporal_intent_attested(
                            validated.temporal_intent, payload.current_message, current_bindings
                        )
                        else TemporalIntent()
                    ),
                )
            snapshot = resolve_effective_as_of(
                request_as_of=payload.request_filters.as_of,
                temporal_intent=(
                    validated.temporal_intent
                    if validated.outcome is TurnOutcome.RESOLVED
                    or validated.outcome is TurnOutcome.STANDALONE
                    else TemporalIntent()
                ),
                bindings=validated.active_bindings,
                reference_time=payload.reference_time,
            )
        except TurnResolutionError as exc:
            return self._fallback(
                payload,
                latency_ms=latency_ms,
                failure_code=exc.code,
                failure_field=exc.field,
                finish_reason=completion.finish_reason,
                provider=provider,
                model=model,
                usage=usage,
            )

        resolution = _apply_snapshot_clarify(validated, snapshot)
        retrieval = _retrieval_inputs(payload, resolution, snapshot)
        diagnostics = _diagnostics(
            payload=payload,
            resolution=resolution,
            snapshot=snapshot,
            retrieval=retrieval,
            attempted=True,
            latency_ms=latency_ms,
            provider=provider,
            model=model,
            finish_reason=completion.finish_reason,
            usage=usage,
            routing_origin="resolver",
        )
        if kept_after is not None:
            # The rewrite or a binding was rejected; the rest of the resolution stands.
            diagnostics["kept_after"] = {"code": kept_after.code, "field": kept_after.field}
        return ResolvedTurn(
            resolution=resolution,
            snapshot=snapshot,
            retrieval=retrieval,
            diagnostics=diagnostics,
            usage=usage,
            latency_ms=latency_ms,
            attempted=True,
            interpretation=(
                _interpretation_text(resolution)
                if resolution.outcome is TurnOutcome.RESOLVED
                else None
            ),
        )

    def _fallback(
        self,
        payload: TurnResolutionInput,
        *,
        latency_ms: int,
        failure_code: str,
        finish_reason: str | None,
        provider: str,
        model: str,
        usage: ChatUsage | None = None,
        failure_field: str | None = None,
    ) -> ResolvedTurn:
        resolution = fallback_resolution(payload.current_message)
        # Deterministic recovery of the user's own scenario or period, for any failure.
        linked = linked_scenario(payload) or carried_period_scenario(payload)
        if linked is not None:
            resolution = validate_turn_resolution(linked, payload)
        snapshot = resolve_effective_as_of(
            request_as_of=payload.request_filters.as_of,
            temporal_intent=resolution.temporal_intent,
            bindings=(),
            reference_time=payload.reference_time,
        )
        retrieval = _retrieval_inputs(payload, resolution, snapshot)
        return ResolvedTurn(
            resolution=resolution,
            snapshot=snapshot,
            retrieval=retrieval,
            diagnostics=_diagnostics(
                payload=payload,
                resolution=resolution,
                snapshot=snapshot,
                retrieval=retrieval,
                attempted=True,
                latency_ms=latency_ms,
                provider=provider,
                model=model,
                finish_reason=finish_reason,
                usage=usage,
                failure_code=failure_code,
                failure_field=failure_field,
                routing_origin="fallback",
            ),
            usage=usage,
            latency_ms=latency_ms,
            attempted=True,
            interpretation=_interpretation_text(resolution),
        )


def presentation_followup_resolution(
    payload: TurnResolutionInput,
    *,
    reason: str,
    inherited_as_of: datetime | None = None,
    inherited_snapshot_origin: str | None = None,
    inherited_document_id: uuid.UUID | None = None,
    inherited_metadata_filter: dict[str, str] | None = None,
) -> ResolvedTurn:
    """Construct a validated presentation follow-up without the standalone bypass."""
    resolution = validate_turn_resolution(
        TurnResolution(
            outcome=TurnOutcome.RESOLVED,
            relation=TurnRelation.FOLLOW_UP,
            followup_mode=FollowupMode.PRESENTATION_ONLY,
            effective_question=payload.current_message,
            reason=reason,
        ),
        payload,
    )
    if inherited_as_of is not None and payload.request_filters.as_of is None:
        origin = None
        if inherited_snapshot_origin:
            try:
                origin = SnapshotOrigin(inherited_snapshot_origin)
            except ValueError:
                origin = SnapshotOrigin.REQUEST_AS_OF
        snapshot = EffectiveSnapshot(
            as_of=inherited_as_of,
            origin=origin or SnapshotOrigin.REQUEST_AS_OF,
            suppress_web=True,
        )
    else:
        snapshot = resolve_effective_as_of(
            request_as_of=payload.request_filters.as_of,
            temporal_intent=resolution.temporal_intent,
            bindings=resolution.active_bindings,
            reference_time=payload.reference_time,
        )
    retrieval = _retrieval_inputs(payload, resolution, snapshot)
    document_id = payload.request_filters.document_id or inherited_document_id
    metadata_filter = dict(payload.request_filters.metadata_filter)
    if not metadata_filter and inherited_metadata_filter:
        metadata_filter = dict(inherited_metadata_filter)
    retrieval = EffectiveRetrievalInputs(
        query=retrieval.query,
        normalized_scope=retrieval.normalized_scope,
        document_id=document_id,
        metadata_filter=metadata_filter,
        as_of=retrieval.as_of,
        suppress_web=bool(
            retrieval.suppress_web
            or document_id
            or metadata_filter
            or retrieval.as_of
            or payload.request_filters.as_of
        ),
        requested_source_scope=retrieval.requested_source_scope,
        effective_source_scope=retrieval.effective_source_scope,
        source_scope_origin=retrieval.source_scope_origin,
        source_scope_reason=retrieval.source_scope_reason,
    )
    return ResolvedTurn(
        resolution=resolution,
        snapshot=snapshot,
        retrieval=retrieval,
        diagnostics=_diagnostics(
            payload=payload,
            resolution=resolution,
            snapshot=snapshot,
            retrieval=retrieval,
            attempted=False,
            latency_ms=0,
            routing_origin="deterministic",
            bypass_reason=reason,
        ),
        usage=None,
        latency_ms=0,
        attempted=False,
        interpretation=_interpretation_text(resolution),
    )


def correction_preflight(payload: TurnResolutionInput) -> ResolvedTurn | None:
    """Reuse only a unique, literal user-authored correction with no new cutoff."""
    resolution = linked_scenario(payload)
    if resolution is None or resolution.outcome is not TurnOutcome.RESOLVED:
        return None
    if re.search(
        r"\bas of\b|\bknown (?:by|at)\b|\bpublished\b|তারিখ পর্যন্ত|পূর্বে",
        payload.current_message,
        re.I,
    ):
        return None
    try:
        return _deterministic_resolution(
            payload, validate_turn_resolution(resolution, payload), "linked_correction"
        )
    except TurnResolutionError:
        return None


def bypass_resolution(
    payload: TurnResolutionInput,
    *,
    reason: str,
) -> ResolvedTurn:
    """Skip the model and keep the raw current message."""
    resolution = TurnResolution(
        outcome=TurnOutcome.STANDALONE,
        relation=TurnRelation.STANDALONE,
        effective_question=payload.current_message,
        reason=reason,
    )
    return _deterministic_resolution(payload, resolution, reason)


def _deterministic_resolution(
    payload: TurnResolutionInput,
    resolution: TurnResolution,
    reason: str,
) -> ResolvedTurn:
    snapshot = resolve_effective_as_of(
        request_as_of=payload.request_filters.as_of,
        temporal_intent=resolution.temporal_intent,
        bindings=resolution.active_bindings,
        reference_time=payload.reference_time,
    )
    retrieval = _retrieval_inputs(payload, resolution, snapshot)
    return ResolvedTurn(
        resolution=resolution,
        snapshot=snapshot,
        retrieval=retrieval,
        diagnostics=_diagnostics(
            payload=payload,
            resolution=resolution,
            snapshot=snapshot,
            retrieval=retrieval,
            attempted=False,
            latency_ms=0,
            bypass_reason=reason,
            routing_origin="deterministic" if resolution.active_bindings else "fallback",
        ),
        usage=None,
        latency_ms=0,
        attempted=False,
        interpretation=_interpretation_text(resolution) if resolution.active_bindings else None,
    )


def _apply_snapshot_clarify(
    resolution: TurnResolution,
    snapshot: EffectiveSnapshot,
) -> TurnResolution:
    if not snapshot.clarify or resolution.outcome is TurnOutcome.CLARIFY:
        return resolution
    return resolution.model_copy(
        update={
            "outcome": TurnOutcome.CLARIFY,
            "clarification_question": (
                resolution.clarification_question
                or (
                    "Your requested date differs from the date selected for this request. "
                    "Which date would you like to use?"
                    if snapshot.clarify_reason and "conflicts" in snapshot.clarify_reason
                    else "Which exact date would you like me to check? Please use YYYY-MM-DD."
                )
            ),
            "reason": resolution.reason or snapshot.clarify_reason,
        }
    )


def _interpretation_text(resolution: TurnResolution) -> str | None:
    if resolution.outcome in {TurnOutcome.FALLBACK, TurnOutcome.CLARIFY}:
        return None
    lines = [
        f"outcome: {resolution.outcome.value}",
        f"relation: {resolution.relation.value}",
        f"search context only: {resolution.effective_question}",
    ]
    if resolution.active_bindings:
        bindings = "; ".join(
            f"{binding.kind.value}={binding.active_value} ({binding.origin.value})"
            for binding in resolution.active_bindings
        )
        lines.append(f"conversation bindings: {bindings}")
        lines.append(
            "Only user literals and user-adopted values supply scenario assumptions. "
            "Assistant references identify what to verify; citation references identify "
            "sources. Neither establishes factual authority."
        )
    return "\n".join(lines)


def _diagnostics(
    *,
    payload: TurnResolutionInput,
    resolution: TurnResolution,
    snapshot: EffectiveSnapshot,
    retrieval: EffectiveRetrievalInputs,
    attempted: bool,
    latency_ms: int,
    provider: str | None = None,
    model: str | None = None,
    finish_reason: str | None = None,
    usage: ChatUsage | None = None,
    failure_code: str | None = None,
    failure_field: str | None = None,
    bypass_reason: str | None = None,
    routing_origin: str = "resolver",
) -> dict[str, Any]:
    query_changed = retrieval.query != payload.current_message
    diagnostics: dict[str, Any] = {
        "normalized_scope": retrieval.normalized_scope.model_copy(
            update={
                "current_reference_time": payload.reference_time,
                "project_defaults": payload.domain_instructions,
            }
        ).model_dump(mode="json"),
        "version": TURN_RESOLUTION_VERSION,
        "prompt_version": TURN_RESOLUTION_PROMPT_VERSION,
        "outcome": resolution.outcome.value,
        "relation": resolution.relation.value,
        "reason": resolution.reason,
        "effective_question": resolution.effective_question,
        "followup_mode": resolution.followup_mode.value,
        "new_factual_facets": list(resolution.new_factual_facets),
        "active_bindings": [
            binding.model_dump(mode="json") for binding in resolution.active_bindings
        ],
        "referenced_message_ids": [
            str(item) for item in referenced_message_ids(resolution.active_bindings)
        ],
        "history_message_count": len(payload.history),
        "temporal_intent": resolution.temporal_intent.model_dump(mode="json"),
        "snapshot": snapshot.model_dump(mode="json"),
        "query_changed": query_changed,
        "filter_changed": retrieval.as_of != payload.request_filters.as_of,
        "requested_source_scope": retrieval.requested_source_scope.value,
        "effective_source_scope": retrieval.effective_source_scope.value,
        "source_scope_origin": retrieval.source_scope_origin,
        "source_scope_reason": retrieval.source_scope_reason,
        "attempted": attempted,
        "latency_ms": latency_ms,
        "routing_origin": routing_origin,
    }
    if bypass_reason is not None:
        diagnostics["bypass_reason"] = bypass_reason
    if provider is not None:
        diagnostics["provider"] = provider
    if model is not None:
        diagnostics["model"] = model
    if finish_reason is not None:
        diagnostics["finish_reason"] = finish_reason
    if usage is not None:
        diagnostics["usage"] = {
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
        }
    if failure_code is not None:
        diagnostics["failure_code"] = failure_code
    if failure_field is not None:
        diagnostics["failure_field"] = failure_field
    return diagnostics


def _elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


def _current_temporal_intent_attested(
    intent: TemporalIntent, message: str, bindings: list[ReferenceBinding]
) -> bool:
    if intent.kind is TemporalIntentKind.TODAY:
        return bool(re.search(r"\b(?:today|current|now)\b|আজ|বর্তমান|এখন", message, re.I))
    if intent.kind is TemporalIntentKind.YESTERDAY:
        return bool(re.search(r"\byesterday\b|গতকাল", message, re.I))
    if intent.kind in {
        TemporalIntentKind.EXACT_DATE,
        TemporalIntentKind.DAY_BEFORE_IDENTIFIED_DATE,
    }:
        # The resolver already validated each retained literal against the
        # current user message, including normalized Bangla numerals. Scope
        # normalization is not an exact/day-before anchor parser.
        for binding in bindings:
            if binding.kind is BindingKind.PERIOD_DATE:
                try:
                    if parse_iso_calendar_date(binding.active_value) == intent.anchor_date:
                        return True
                except TurnResolutionError:
                    continue
        return False
    return intent.kind in {TemporalIntentKind.NONE, TemporalIntentKind.UNBOUNDED}
