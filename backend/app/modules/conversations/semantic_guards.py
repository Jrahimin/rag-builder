"""Versioned bounded domain grammar, separate from general evidence orchestration."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import regex


@dataclass(frozen=True, slots=True)
class SemanticGuardResult:
    version: str
    outcome: Literal["not_applicable", "scoped", "unverifiable"]
    claim: str
    evidence: str


def evaluate_section_190(
    claim: str, evidence: str, clause_negation: regex.Pattern
) -> SemanticGuardResult:
    scoped = condition_polarity_scope(claim, evidence, clause_negation)
    return SemanticGuardResult(
        "companies.section190.v1",
        "unverifiable"
        if scoped is None
        else "not_applicable"
        if scoped == (claim, evidence)
        else "scoped",
        scoped[0] if scoped is not None else claim,
        scoped[1] if scoped is not None else evidence,
    )


def condition_polarity_scope(
    claim: str, evidence: str, clause_negation: regex.Pattern
) -> tuple[str, str] | None:
    """Keep absence in a conditional antecedent out of main predicate polarity.

    Compare only well-bounded absence clauses. Availability, willingness or
    an extra restriction cannot be established by absence alone.
    """
    absent = regex.compile(
        r"(?:যদি|যেক্ষেত্রে)\s+[^,;।\n]{1,100}?(?:হয়\s+নাই|হয়\s+নাই|না\s+থাকেন|না\s+থাকে)"
        r"(?=\s*[,;।]|$)"
    )
    if not absent.search(evidence):
        return claim, evidence

    condition = regex.search(r"\bif\s+[^.;,]{1,120}", claim, flags=regex.I)
    if condition:
        phrase = condition.group()
        if regex.search(r"\b(?:unwilling|unavailable|willing|available)\b", phrase, regex.I):
            return None
        negative = regex.search(r"\b(?:none of|no)\b", phrase, regex.I)
        if not negative:
            if clause_negation.search(phrase):
                return None
            # Preserve an affirmative/negative condition mismatch.
            return claim, evidence
        claim = claim[: condition.start()] + claim[condition.end() :]
    return claim, absent.sub("", evidence)
