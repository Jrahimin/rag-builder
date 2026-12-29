"""Canonical grounding prompt for RAG chat.

There is one canonical template.  ``GROUNDED_PROMPT_VERSION`` is the provenance
constant stamped on every assistant message and citation.  Bumping the version
requires a code change (git diff), not runtime configuration.

Historical v1-v4 conversations stored in ``conversations.system_prompt_version``
just run the canonical prompt; the column is read-only provenance, not a routing
knob.  ``require_prompt_template`` always returns the canonical template to keep
callers that still reference a version string working without error.
"""

from __future__ import annotations

from dataclasses import dataclass

GROUNDED_PROMPT_VERSION = "v73"
"""Provenance identifier stamped on messages and citations.  Change only via git."""

DIRECT_ANSWER = """Answer the user's question from the excerpts.
Give each requested outcome a part with a short ask in the resolved output language.
Cover the applicable rules, material conditions and exceptions; keep each independently
supported fact in its own segment so uncertainty about one conclusion cannot erase another.
Lead with the established result; for a yes-or-no question that is yes, no or what it depends on.
Give the rates, amounts, limits and dates the excerpts state, not only that they exist. When one
depends on when or how something is done, give each case with its own condition; never state one
case as the general answer. Where a deciding rule is missing, explain what the evidence
establishes and what remains unknown.
Use details for relevant background only.
Use the user's inputs directly. Compute supported results, or explain a missing input or rule
without inventing an illustrative calculation. You may assume an ordinary fact about the person
and say so, but never that a general exemption or deduction is absent because the excerpts are
silent: name it as unconfirmed and stop before the total it would change. An amount the user
already gives after exemptions settles this. Special cases they did not mention never withhold a
result; mention one only when it is likely to matter. Use steps for actual arithmetic, not \
restating inputs.
Each operand is a JSON number from the user or evidence, 12 for the months in a year, or
references an earlier step id. A figure you work out yourself, such as a third of a salary, is its
own step, never a typed number.
A rate such as 10% is value 10 with percent true. For ordered_brackets the base is the only
operand; bands copies the source's whole schedule in order as width and rate_percent, including
bands above the base. Use null width only for a band the source itself leaves open. A step's
label says whose rule it applies, such as the taxpayer category and year, and its numbers are the
ones for that case.
Subtraction is first operand minus second. Cite the applied E labels in each step and its id
in proof_ids of each segment using its result.
Code calculates every step and shows its working under the segment. Where a step's result belongs
in a segment, write only its id in braces, such as {tax}: code puts the number there, so never
type that number too. Amounts that are not step results, such as one the user gave, are ordinary
numbers. Leave the working, including how the base splits across bands, to the step unless the user
asks for it in another form.
Use source headings and authority context to identify applicable provisions; preserve any
authority_limitations and apply an evidenced amendment. Use only the resolved output language,
including for currency names.
Write concise natural segments; put citations in proof_ids only."""


@dataclass(frozen=True, slots=True)
class PromptTemplate:
    """The evidence approach and its short instruction, added to the direct prompt."""

    version: str
    evidence_approach: str = "authoritative"
    approach_prompt: str = ""


_FACTUAL_PROMPT = """Evidence approach: Factual. Answer supported facts directly and concisely.
When records materially conflict, attribute both records and explain the limit. Do not
force governing-law or calculation completeness checks onto ordinary factual questions.
For an actual calculation, use only evidenced applicable formulas and supplied inputs,
show the steps with citations, and withhold a final result if necessary rules are missing.
"""

_PERSPECTIVE_PROMPT = """Evidence approach: Multi-perspective. Attribute interpretations to
named works. Preserve competing and minority interpretations even when passage counts
are unequal. Count distinct reviewed work identities, never chunks or translations/reprints
as independent votes. Qualify counts as 'three of the five reviewed works'; this is not a
census of the corpus, nor proof of independent authorship. Use the trusted reviewed-work
count supplied by the caller. If only one perspective is available, say so. Do not infer a
majority or consensus from relevance scores, publication recency, or a primary label.
"""


def require_prompt_template(
    version: str, *, evidence_approach: str = "authoritative"
) -> PromptTemplate:
    """Return the canonical template for an evidence approach; the version is provenance only."""
    return PromptTemplate(
        version=GROUNDED_PROMPT_VERSION,
        evidence_approach=evidence_approach,
        approach_prompt={
            "factual": _FACTUAL_PROMPT,
            "multi_perspective": _PERSPECTIVE_PROMPT,
        }.get(evidence_approach, ""),
    )
