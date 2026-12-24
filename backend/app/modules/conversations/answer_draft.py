"""Canonical answer draft: constraints never substitute for factual verification."""

from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.modules.conversations.calculation_graph import Operation
from app.modules.conversations.ports import ContextChunk
from app.platform.providers.contracts.llm import StructuredOutput


def _strict_fields(schema: dict[str, Any]) -> None:
    """Require explicit nulls on the wire, accept omitted optional fields locally."""
    schema["required"] = list(schema["properties"])
    for field in schema["properties"].values():
        field.pop("default", None)


class Fact(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra=_strict_fields)
    proof_ids: list[str] = Field(min_length=1, max_length=24)
    text: str = Field(min_length=1, max_length=6000)


class StepOperand(BaseModel):
    # Exactly one of a literal number or an earlier step's id.
    model_config = ConfigDict(extra="forbid", strict=True, json_schema_extra=_strict_fields)
    value: float | None = None
    percent: bool = False
    step: str | None = Field(default=None, max_length=40)


class StepBand(BaseModel):
    # A null width is a band the source itself leaves open, not the last one the base reaches.
    model_config = ConfigDict(extra="forbid", strict=True, json_schema_extra=_strict_fields)
    width: float | None = None
    rate_percent: float


class DirectStep(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra=_strict_fields)
    id: str = Field(min_length=1, max_length=40)
    label: str = Field(min_length=1, max_length=400)
    operation: Operation
    operands: list[StepOperand] = Field(min_length=1, max_length=24)
    bands: list[StepBand] = Field(max_length=24)
    result: float = Field(strict=True)
    proof_ids: list[str] = Field(min_length=1, max_length=24)


class DirectPart(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra=_strict_fields)
    ask: str = Field(min_length=1, max_length=400)
    segments: list[Fact] = Field(max_length=24)


class DirectDraft(BaseModel):
    """One contract for every direct question."""

    model_config = ConfigDict(extra="forbid")
    # The model writes fields in this order, so it calculates before it states a figure.
    steps: list[DirectStep]
    parts: list[DirectPart] = Field(min_length=1, max_length=12)
    details: list[Fact] = Field(max_length=24)

    @classmethod
    def contract(cls) -> StructuredOutput:
        return StructuredOutput("direct_answer_v3", cls.model_json_schema())


def _number(value: Any) -> Decimal:
    # Read the raw JSON number, so an integer keeps integer precision.
    return Decimal(str(value))


def labeled_evidence(
    chunks: list[ContextChunk],
    *,
    labels: dict[str, str] | None = None,
    cited: set[str] | None = None,
) -> dict[str, dict[str, Any]]:
    labels = labels or {str(chunk.chunk_id): f"E{i}" for i, chunk in enumerate(chunks, 1)}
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
        if cited is None
        or str(c.chunk_id) in cited
        or c.metadata.get("authority_limitations")
        or cited.intersection(c.metadata.get("proof_unit_chunk_ids") or ())
    }


def decode_envelope(content: str) -> dict[str, Any]:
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
    return raw if isinstance(raw, dict) and "__ambiguous__" not in raw else {}


def draft_interruption(finish_reason: str | None) -> str | None:
    if finish_reason in {None, "stop", "completed", "end_turn"}:
        return None
    return (
        "draft_truncated"
        if finish_reason in {"length", "max_tokens", "max_output_tokens"}
        else "draft_interrupted"
    )


def linked_proof_ids(cited: list[str], by_id: dict[str, ContextChunk]) -> list[str] | None:
    """Include required governing excerpts only. A broken link invalidates the unit."""
    selected = dict.fromkeys(cited)
    pending = list(selected)
    while pending:
        key = pending.pop()
        if key not in by_id:
            return None
        for link in by_id[key].metadata.get("proof_unit_chunk_ids") or ():
            if str(link) not in selected:
                selected[str(link)] = None
                pending.append(str(link))
    return list(selected)


_PROSE_MARKERS = re.compile(
    r"\s*(?:[\[(]E\d+(?:\s*[,;]\s*E\d+)*[\])]|\ue200cite(?:\ue202E\d+)+\ue201)"
)

# A calculated figure in a sentence: the step's id in braces. Code writes the number.
STEP_FIGURE = re.compile(r"\{([^{}]{1,40})\}")


def parse_direct_draft(
    content: str,
    chunks: list[ContextChunk],
    *,
    finish_reason: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Validate rows independently; bind E-labels to chunk IDs and step references.

    Segments sit inside their part, so the part each answers comes from structure.
    References are hints: one that resolves to nothing is ignored, never fatal.
    """
    raw = decode_envelope(content)
    interruption = draft_interruption(finish_reason)
    part_rows, detail_rows, step_rows = raw.get("parts"), raw.get("details"), raw.get("steps")
    if (
        interruption == "draft_interrupted"
        or not isinstance(part_rows, list)
        or not part_rows
        or len(part_rows) > 12
        or not all(
            isinstance(p, dict) and isinstance(p.get("ask"), str) and p["ask"].strip()
            for p in part_rows
        )
    ):
        part_rows, detail_rows, step_rows = [], [], []
        failure = "draft_envelope_invalid"
    else:
        failure = None
    parts = [p["ask"].strip() for p in part_rows]
    rows: list[tuple[int | None, Any]] = [
        (i, row)
        for i, p in enumerate(part_rows)
        for row in (p.get("segments") if isinstance(p.get("segments"), list) else [])
    ] + [(None, row) for row in (detail_rows if isinstance(detail_rows, list) else [])]
    if len(rows) > 60:
        rows = rows[:60]
        interruption = "draft_truncated"
    failure = failure or ("draft_segments_invalid" if rows else "draft_empty")
    proofs = {f"E{i}": str(c.chunk_id) for i, c in enumerate(chunks, 1)}
    by_id = {str(c.chunk_id): c for c in chunks}
    issues: list[dict[str, str]] = []
    step_rows = step_rows if isinstance(step_rows, list) else []
    steps: dict[str, dict[str, Any]] = {}
    for i, row in enumerate(step_rows):
        try:
            step = DirectStep.model_validate(row)
        except ValueError:
            issues.append({"type": "invalid_calculation", "path": f"steps.{i}"})
            continue
        # Dependencies come from operands; only known E labels count as a step's proofs.
        labels = [proofs[k] for k in step.proof_ids if k in proofs]
        linked = linked_proof_ids(labels, by_id) if labels else None
        if not labels:
            # A step on an earlier result and a user amount cites no excerpt of its own.
            linked = list(
                dict.fromkeys(
                    p for o in step.operands if o.step in steps for p in steps[o.step]["proof_ids"]
                )
            )
        if (
            step.id in steps
            or step.id in proofs
            or not linked
            or any(o.value is None and o.step is None for o in step.operands)
        ):
            issues.append({"type": "invalid_calculation", "path": f"steps.{i}"})
            continue
        steps[step.id] = {
            "id": step.id,
            "label": step.label,
            "operation": step.operation,
            "operands": [
                {
                    "value": None if o.value is None else _number(r.get("value")),
                    "percent": o.percent,
                    "step": o.step,
                }
                for o, r in zip(step.operands, row["operands"], strict=True)
            ],
            "bands": [
                {
                    "width": None if b.width is None else _number(r.get("width")),
                    "rate_percent": _number(r.get("rate_percent")),
                }
                for b, r in zip(step.bands, row["bands"], strict=True)
            ],
            "result": _number(row["result"]),
            "proof_ids": linked,
        }
    segments: list[dict[str, Any]] = []
    for i, (part, row) in enumerate(rows):
        try:
            segment = Fact.model_validate(row)
        except ValueError:
            issues.append({"type": "invalid_segment", "path": f"segments.{i}"})
            continue
        text = _PROSE_MARKERS.sub("", segment.text).strip()
        figures = STEP_FIGURE.findall(text)
        if any(k not in steps for k in figures):
            issues.append({"type": "invalid_segment", "path": f"segments.{i}"})
            continue
        cited_steps = list(dict.fromkeys(k for k in [*segment.proof_ids, *figures] if k in steps))
        labels = [k for k in segment.proof_ids if k in proofs]
        if not text or not (labels or cited_steps):
            issues.append({"type": "missing_proof", "path": f"segments.{i}"})
            continue
        # A segment that cites only steps borrows their excerpts once they pass the check.
        linked = linked_proof_ids([proofs[k] for k in labels], by_id) if labels else []
        if labels and not linked:
            issues.append({"type": "missing_link", "path": f"segments.{i}"})
            continue
        segments.append(
            {
                "assertion_id": "A" + hashlib.sha256(f"{i}:{text}".encode()).hexdigest()[:20],
                "text": text,
                "part": part,
                "proof_ids": linked,
                "steps": cited_steps,
            }
        )
    rejected = len(issues)
    return "\n\n".join(row["text"] for row in segments), {
        "version": "direct_answer_v3",
        "status": "failed_verification"
        if not segments
        else "rendered_partial"
        if rejected or interruption
        else "rendered",
        "reason": interruption or (None if segments else failure),
        "parts": parts,
        "segments": segments,
        "steps": steps,
        "candidate_count": len(segments) + len(steps) + rejected,
        "rejected_segment_count": rejected,
        "issues": issues,
    }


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
    dependents = value.get("unsupported_step_dependents")
    if isinstance(dependents, int) and not isinstance(dependents, bool):
        result["unsupported_step_dependents"] = max(0, min(60, dependents))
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
