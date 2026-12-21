"""Summarize saved replay results without making additional provider calls."""

from __future__ import annotations

import argparse
import json
import re
import statistics
import unicodedata
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path


def expected_fact_presence(case: str, content: str) -> dict[str, bool]:
    """Smoke checks, not proof of arithmetic, attribution or rule applicability."""
    expected = {
        "gross": ["800000", "6000", "39000"],
        "taxable": ["110000", "6000", "104000"],
        "rebate": ["3%", "10%", "750000"],
        "film_conflict": ["1998", "1999"],
    }.get(case, [])
    normalized = "".join(
        str(unicodedata.decimal(char)) if char.isdecimal() else char
        for char in unicodedata.normalize("NFKC", content)
    )
    amounts = {item.replace(",", "") for item in re.findall(r"\d[\d,]*", normalized)}
    scales = {"lakh": 100_000, "lac": 100_000, "লাখ": 100_000, "লক্ষ": 100_000}
    for number, unit in re.findall(
        r"(\d[\d,]*(?:\.\d+)?)\s*(lakh|lac|লাখ|লক্ষ)", normalized, re.IGNORECASE
    ):
        amount = Decimal(number.replace(",", "")) * scales[unit.casefold()]
        if amount == amount.to_integral_value():
            amounts.add(str(int(amount)))
    return {
        fact: bool(re.search(rf"(?<!\d){re.escape(fact[:-1])}\s*%", normalized))
        if fact.endswith("%")
        else fact in amounts
        for fact in expected
    }


def _records(path: Path):
    if path.is_file():
        yield from json.loads(path.read_text(encoding="utf-8"))
        return
    files = set(path.glob("Q[0-9][0-9].json")) | set(path.glob("*.private.json"))
    if not files:
        raise ValueError(f"No Test Lab or private captures in {path}")
    for file in sorted(files):
        data = json.loads(file.read_text(encoding="utf-8"))
        if "retrieval_args" in data and "retrieval" in data:
            continue  # Input packets sit beside their frozen replay outputs.
        assistant = data.get("response") or data.get("answer")
        if file.name.endswith(".private.json") and (result := data.get("result")):
            assistant = {
                **result,
                "content": result["answer"],
                "total_latency_ms": result.get("complete_turn_latency_ms"),
                "metadata": {
                    "lifecycle": result.get("lifecycle"),
                    "terminal_outcome": result.get("execution", {}).get("terminal"),
                },
            }
        if not isinstance(assistant, dict):
            yield {
                "case": data.get("case") or file.stem,
                "capture": file.name,
                "error_type": "missing_response",
            }
            continue
        yield {
            "case": data.get("case") or file.stem,
            "assistant": assistant,
            "conversation_id": assistant.get("conversation_id"),
            "capture": file.name,
            "packet_sha": data.get("sha256") or data.get("sha"),
            "lookup_drift": len(data["drift"]) if "drift" in data else None,
            "missing_lookups": data.get("missing_lookups", data.get("missing")),
            "elapsed_ms": assistant.get("total_latency_ms"),
        }


def _review(record: dict) -> dict:
    assistant = record.get("assistant") or {}
    meta = assistant.get("metadata") or {}
    life = meta.get("lifecycle") or {}
    stages = life.get("stages_ms") or {}
    funnel = meta.get("evidence_funnel") or {}
    return {
        "capture": record.get("capture"),
        "packet_sha": record.get("packet_sha"),
        "lookup_drift": record.get("lookup_drift"),
        "missing_lookups": record.get("missing_lookups"),
        "index": assistant.get("index_build_id"),
        "prompt": assistant.get("prompt_version"),
        "platform_coverage": (meta.get("terminal_outcome") or {}).get("coverage"),
        "unanswered_parts": (meta.get("published_requirements") or {}).get("unanswered_parts"),
        "evidence": {
            key: funnel.get(key)
            for key in ("fused", "hydrated", "deduped", "admitted", "context_selected", "cited")
        },
        "cited_documents": (meta.get("evidence_summary") or {}).get("cited_documents"),
        "stages_ms": {
            key: stages.get(key)
            for key in (
                "resolution",
                "retrieval",
                "preparation",
                "answer_generation",
                "claim_verification",
            )
        },
        "total_ms": record.get("elapsed_ms"),
        "llm_usage": life.get("all_llm_usage"),
    }


def summarize(paths: list[Path]) -> dict:
    results = {}
    for path in paths:
        groups = defaultdict(list)
        for record in _records(path):
            key = record["case"]
            if record.get("context_ceiling") is not None:
                key += f"@{record['context_ceiling']}"
            groups[key].append(record)
        if not groups:
            raise ValueError(f"No evaluation attempts in {path}")
        cases = {}
        for case, records in groups.items():
            reviews = [_review(r) for r in records]
            phases = {}
            for phase, subset in (
                ("first_case_turn", reviews[:1]),
                ("subsequent_case_turns", reviews[1:]),
                ("all", reviews),
            ):
                values = [r["total_ms"] for r in subset if r["total_ms"] is not None]
                prep = [r["stages_ms"]["preparation"] for r in subset]
                prep = [value for value in prep if value is not None]
                phases[phase] = {
                    "n": len(values),
                    "p50_ms": statistics.median(values) if values else None,
                    "p95_ms": statistics.quantiles(values, n=100, method="inclusive")[94]
                    if len(values) > 1
                    else None,
                    "preparation_p50_ms": statistics.median(prep) if prep else None,
                    "range_ms": [min(values), max(values)] if values else None,
                }
            cases[case] = {
                "attempts": reviews,
                "platform_coverage_counts": dict(
                    Counter(r["platform_coverage"] or "unknown" for r in reviews)
                ),
                "timings": phases,
                "answered": sum(
                    bool(r.get("assistant", {}).get("content"))
                    and not r["assistant"].get("insufficient_evidence_reason")
                    and r["assistant"].get("metadata", {}).get("turn_resolution", {}).get("outcome")
                    != "clarify"
                    for r in records
                ),
                "clarified": sum(
                    r.get("assistant", {})
                    .get("metadata", {})
                    .get("turn_resolution", {})
                    .get("outcome")
                    == "clarify"
                    for r in records
                ),
                "refused": sum(
                    bool(r.get("assistant", {}).get("insufficient_evidence_reason"))
                    for r in records
                ),
                "errors": sum("error_type" in r for r in records),
                "claim_verified": sum(
                    r.get("assistant", {}).get("grounded") is True for r in records
                ),
                "expected_fact_presence": [
                    expected_fact_presence(r["case"], r.get("assistant", {}).get("content", ""))
                    for r in records
                ],
                "provider_work": [
                    (r.get("assistant", {}).get("metadata", {}).get("lifecycle") or {}).get(
                        "counts"
                    )
                    for r in records
                ],
                "conversation_ids": [r.get("conversation_id") for r in records],
            }
        if path.stem in results:
            raise ValueError(f"Duplicate run name: {path.stem}")
        results[path.stem] = cases
    return {
        "version": "rag-enhancement-evaluation.v1",
        "caveats": [
            "Directory captures use server total time. Frozen retrieval counts describe the "
            "packet. Compare downstream stages only. Preparation includes resolution and search.",
            "First/subsequent turns use input order (filename order for directories), "
            "not verified cold/warm provider caches.",
            "No database or provider caches were evicted. "
            "p95 is descriptive interpolation with very few samples.",
            "Refusals and errors are included in timing summaries and counted separately; "
            "faster refusals do not establish a quality-preserving speedup.",
            "Claim verification is separate from required evidence coverage "
            "and human answer-quality review.",
            "Expected-fact presence is a smoke check only; an answered turn or matching number "
            "does not establish correct arithmetic, attribution or applicability.",
        ],
        "runs": results,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", nargs="+", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(summarize(args.results), indent=2) + "\n", encoding="utf-8")
