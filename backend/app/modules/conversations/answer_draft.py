"""Canonical answer draft: constraints never substitute for factual verification."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema

from app.modules.conversations.calculation_graph import CalculationGraph, Operation
from app.modules.conversations.ports import ContextChunk
from app.platform.providers.contracts.llm import StructuredOutput


def _strict_fields(schema: dict[str, Any]) -> None:
    """Require explicit nulls on the wire, accept omitted optional fields locally."""
    schema["required"] = list(schema["properties"])
    for field in schema["properties"].values():
        field.pop("default", None)


class Fact(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra=_strict_fields)
    proof_ids: list[str] = Field(max_length=24)
    text: str = Field(min_length=1, max_length=6000)


class DirectSegment(Fact):
    assertion_id: str | None = Field(default=None, min_length=1, max_length=80)

    def stable_id(self, position: int) -> str:
        return (
            self.assertion_id
            or "A" + hashlib.sha256((str(position) + ":" + self.text).encode()).hexdigest()[:20]
        )


class AnswerSegment(DirectSegment):
    model_config = ConfigDict(json_schema_extra=None)
    requirement_ids: list[str] = Field(default_factory=list, max_length=12)
    calculation_references: list[str] = Field(default_factory=list, max_length=32)


class DraftNotice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["documentary_scope", "proposal_scope", "unresolved_applicability"]
    proof_ids: list[str] = Field(max_length=24)

    @model_validator(mode="before")
    @classmethod
    def normalize_notice(cls, value: Any) -> Any:
        # Never publish model-written notice prose. An unknown limitation
        # remains unresolved, with its original proof scope (global if absent).
        if (
            isinstance(value, dict)
            and value.keys() <= {"type", "text", "kind", "proof_ids"}
            and ("type" in value or "text" in value)
            and not ("kind" in value and "type" in value)
        ):
            kind = value.get("kind", value.get("type"))
            if kind not in ("documentary_scope", "proposal_scope", "unresolved_applicability"):
                kind = "unresolved_applicability"
            return {"kind": kind, "proof_ids": value.get("proof_ids", [])}
        return value


class Difference(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: Literal["subtraction", "absolute_difference"]
    left: str
    right: str


class CalculationSegment(DirectSegment):
    model_config = ConfigDict(populate_by_name=True)
    text: str = Field(alias="label", min_length=1, max_length=6000)
    # Calculation references are positional. Only comparisons need model-named facts.
    assertion_id: SkipJsonSchema[str | None] = Field(default=None, min_length=1, max_length=80)
    operation: Operation | None = None
    operands: list[str] = Field(default_factory=list)


class FactDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    segments: list[Fact]


class CalculationDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    segments: list[CalculationSegment]


class DirectDraft(BaseModel):
    """Compact wire shape. Validate rows independently after decoding the envelope."""

    model_config = ConfigDict(extra="forbid")
    segments: list[DirectSegment]
    difference: Difference | None
    missing_period_start: int | None

    @classmethod
    def contract(cls, *, calculation: bool = False, comparison: bool = False) -> StructuredOutput:
        schema = CalculationDraft if calculation else cls if comparison else FactDraft
        return StructuredOutput("direct_answer_v1", schema.model_json_schema())


def labeled_evidence(chunks: list[ContextChunk]) -> dict[str, dict[str, Any]]:
    labels = {str(chunk.chunk_id): f"E{i}" for i, chunk in enumerate(chunks, 1)}
    return {
        f"E{i}": {
            "source": c.filename,
            "page": c.page_number,
            **{
                key: c.metadata[key]
                for key in (
                    "section_title",
                    "heading_path",
                    "source_role",
                    "source_type",
                    "source_revision_label",
                    "source_effective_from",
                    "source_effective_to",
                    "authority_limitations",
                )
                if c.metadata.get(key)
            },
            **(
                {"linked_excerpts": linked}
                if (
                    linked := [
                        labels[str(key)]
                        for key in c.metadata.get("proof_unit_chunk_ids", [])
                        if str(key) in labels and str(key) != str(c.chunk_id)
                    ]
                )
                else {}
            ),
            "text": c.content,
        }
        for i, c in enumerate(chunks, 1)
    }


def decode_envelope(content: str, *, allow_segments: bool = False) -> dict[str, Any]:
    """Duplicate keys are ambiguous even when the JSON decoder would take the last."""

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        row = dict(pairs)
        if len(row) != len(pairs):
            row["__ambiguous__"] = True
        return row

    try:
        raw = json.loads(content, object_pairs_hook=unique) if len(content) <= 400_000 else None
    except (ValueError, RecursionError):
        return {}
    if allow_segments and isinstance(raw, list):
        return {"segments": raw}
    return raw if isinstance(raw, dict) and "__ambiguous__" not in raw else {}


def draft_interruption(finish_reason: str | None) -> str | None:
    if finish_reason in {None, "stop", "completed", "end_turn"}:
        return None
    return (
        "draft_truncated"
        if finish_reason in {"length", "max_tokens", "max_output_tokens"}
        else "draft_interrupted"
    )


def parse_direct_draft(
    content: str,
    chunks: list[ContextChunk],
    *,
    calculation: bool = False,
    user_inputs: frozenset[str] = frozenset(),
    retained_ids: frozenset[str] = frozenset(),
    finish_reason: str | None = None,
) -> tuple[str, dict[str, Any]]:
    raw = decode_envelope(content, allow_segments=True)
    rows = raw.get("segments")
    interruption = draft_interruption(finish_reason)
    if interruption == "draft_interrupted" or not isinstance(rows, list) or len(rows) > 60:
        failure = "draft_envelope_invalid"
        rows = []
    else:
        failure = "draft_segments_invalid" if rows else "draft_empty"
    identities = Counter(
        row["assertion_id"]
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("assertion_id"), str)
    )
    proofs = {f"E{i}": str(c.chunk_id) for i, c in enumerate(chunks, 1)}
    links = {str(c.chunk_id): c.metadata.get("proof_unit_chunk_ids") or [] for c in chunks}
    segments: list[dict[str, Any]] = []
    uncited = 0
    issues = []
    segment: DirectSegment
    position = 0
    for i, row in enumerate(rows):
        issue = {"type": "invalid_segment", "path": f"segments.{i}"}
        issues.append(issue)
        try:
            step = None
            if calculation and isinstance(row, dict):
                if row.get("operation") is not None:
                    issue["type"] = "invalid_calculation"
                    # Reserve failed calculations too, so later references cannot shift.
                    position += 1
                segment = CalculationSegment.model_validate(row)
                if segment.operation:
                    step = [
                        segment.operation,
                        *(
                            f"node:{position - 1}" if token == "previous" else token
                            for token in segment.operands
                        ),
                    ]
                # Ignore only known inputs and node echoes resolved by the graph.
                echoes = user_inputs.union(ref for ref in step or () if ref.startswith("node:"))
                if segment.operation and "previous" in segment.operands:
                    echoes = echoes.union({"previous"})
                segment.proof_ids = [key for key in segment.proof_ids if key not in echoes]
            else:
                segment = DirectSegment.model_validate(row)
        except ValueError:
            continue
        if not segment.proof_ids and not step:
            uncited += 1
            issue["type"] = "missing_proof"
            continue
        # Presentation belongs to the renderer. Never take proof IDs from prose.
        text = re.sub(
            r"\s*(?:\[(?:E?\d+(?:\s*[,;]\s*E?\d+)*\]|E\d+\s*$)|\ue200cite(?:\ue202E\d+)+\ue201)",
            "",
            segment.text,
        ).strip()
        identity = segment.stable_id(i)
        if (
            identities[identity] > int(segment.assertion_id is not None)
            or identity in retained_ids
            or not identity.strip()
            or not text
            or not set(segment.proof_ids) <= proofs.keys()
        ):
            continue
        # Bind the whole selected proof unit before verification, never after approval.
        cited = [proofs[key] for key in segment.proof_ids]
        linked = [str(link) for key in cited for link in links[key]]
        if any(key not in links for key in linked):
            if not step:
                issue["type"] = "missing_link"
            continue
        issues.pop()
        segments.append(
            {
                **({"calculation": step, "position": position} if step else {}),
                "assertion_id": identity,
                "proof_ids": list(dict.fromkeys([*cited, *linked])),
                "text": text,
            }
        )
    difference = None
    if raw.get("difference") is not None:
        try:
            proposal = Difference.model_validate(raw["difference"])
            if proposal.left != proposal.right and {
                proposal.left,
                proposal.right,
            } <= retained_ids | {s["assertion_id"] for s in segments}:
                difference = proposal.model_dump()
        except ValueError:
            pass
    # Empty proof lists supply no publishable facts. Never echo their prose.
    if rows and uncited == len(rows):
        failure = "draft_empty"
    rejected = len(rows) - len(segments)
    return "\n\n".join(row["text"] for row in segments), {
        "version": "direct_answer_v1",
        "status": "failed_verification"
        if not segments
        else "rendered_partial"
        if rejected or interruption
        else "rendered",
        "reason": interruption or (None if segments else failure),
        "segments": segments,
        "difference": difference,
        "missing_period_start": raw.get("missing_period_start"),
        "candidate_count": len(rows),
        "rejected_segment_count": rejected,
        "issues": issues,
    }


class AnswerDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal["answer.draft.v1"] = "answer.draft.v1"
    segments: list[AnswerSegment] = Field(min_length=1, max_length=60)
    notices: list[DraftNotice] = Field(default_factory=list, max_length=6)
    calculations: CalculationGraph = Field(default_factory=CalculationGraph)

    @field_validator("calculations", mode="before")
    @classmethod
    def normalize_node_list(cls, value: Any) -> Any:
        return {"nodes": value} if isinstance(value, list) else value

    @classmethod
    def contract(cls) -> StructuredOutput:
        return StructuredOutput("answer_draft_v1", cls.model_json_schema())

    @classmethod
    def instructions(cls) -> str:
        return (
            'Return only answer.draft.v1 JSON with "segments", optional notices and calculations. '
            "Each segment has text, requirement_ids, proof_ids and optional assertion_id "
            "and calculation_references."
            "\nEach factual segment must reference supplied approved requirement and proof IDs. "
            "Do not put citation markers in text; the renderer assigns them. "
            "Each segment contains one indivisible factual assertion. Preserve its assertion_id "
            "during corrections. Do not invent IDs, assertions, exclusions or new proof. "
            'Omit notices unless necessary. Each notice has only "kind" (documentary_scope, '
            'proposal_scope or unresolved_applicability) and "proof_ids" (approved IDs). Never '
            "turn a limitation into a factual assertion that a proposal was never enacted. "
            "Calculation operands must reference input:key, source:key or node:key supplied in "
            "the prompt; calculations do not establish legal applicability. "
            'Use "calculations":{"nodes":[{"id":"...","operation":"...",'
            '"operands":["..."],"result":"..."}]}. '
            'For calculation segments use "text":"node:ID","calculation_references":["ID"]. '
            "Code renders the verified expression. Operations are addition, subtraction, "
            "multiplication, division, minimum, maximum or ordered_brackets. "
            "Put legal applicability in a separate supported factual segment."
        )


def public_review_diagnostics(value: Any) -> Any:
    """Withhold candidate prose and unapproved quote bindings from message metadata."""
    if not isinstance(value, dict):
        return value
    result = dict(value)
    assessment = result.get("initial_assessment")
    if isinstance(assessment, dict):
        result["initial_assessment"] = {
            k: v for k, v in assessment.items() if k not in {"answer_draft", "evidence_bindings"}
        }
    coverage = result.get("coverage")
    if isinstance(coverage, dict) and isinstance(coverage.get("checks"), list):
        result["coverage"] = {
            **coverage,
            "checks": [
                {k: v for k, v in row.items() if k != "answerable_scope"}
                for row in coverage["checks"]
                if isinstance(row, dict)
            ],
        }
    return result


def public_draft_diagnostics(value: Any) -> dict[str, Any] | None:
    """Public diagnostics contain no unverified assertion or provider payload."""
    if not isinstance(value, dict):
        return None
    result = {
        key: value[key]
        for key in ("version", "status", "reason")
        if isinstance(value.get(key), str) and len(value[key]) <= 100
    }
    count = value.get("candidate_count")
    if isinstance(count, int) and not isinstance(count, bool):
        result["candidate_count"] = max(0, min(60, count))
    if isinstance(value.get("shape_correction"), str) and value["shape_correction"] in {
        "completed",
        "failed",
        "rejected_assertion_or_proof_change",
    }:
        result["shape_correction"] = value["shape_correction"]
    issues = value.get("issues")
    result["issues"] = [
        {
            "type": str(item.get("type", "validation_error"))[:80],
            "path": str(item.get("path", ""))[:160],
        }
        for item in (issues if isinstance(issues, list) else [])[:12]
        if isinstance(item, dict)
    ]
    # Draft bindings are candidate references, not approved evidence. The public
    # claims and citation snapshots carry the verified references separately.
    return result


def render_verified_segments(
    segments: list[dict[str, Any]], *, supported_ids: set[str], proof_indexes: dict[str, int]
) -> str:
    """Render each verified assertion once; preserve exact useful documentary text."""
    rows = []
    seen: set[str] = set()
    rendered: set[tuple[str, tuple[str, ...]]] = set()
    for segment in segments:
        assertion_id = segment["assertion_id"]
        if assertion_id not in supported_ids:
            continue
        if assertion_id in seen:
            raise ValueError("Duplicate verified assertion ID")
        seen.add(assertion_id)
        proofs = list(dict.fromkeys(segment["proof_ids"]))
        calculation = bool(segment.get("calculation_references"))
        if (not proofs and not calculation) or any(proof not in proof_indexes for proof in proofs):
            raise ValueError("Verified assertion has an unbound proof")
        identity = (segment["text"].strip(), tuple(sorted(proofs)))
        if identity in rendered:
            continue
        rendered.add(identity)
        rows.append(
            segment["text"].strip() + "".join(f" [{proof_indexes[proof]}]" for proof in proofs)
        )
    return "\n\n".join(rows)
