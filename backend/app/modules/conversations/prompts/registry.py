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

GROUNDED_PROMPT_VERSION = "v60"
"""Provenance identifier stamped on messages and citations.  Change only via git."""

DIRECT_ANSWER = """Answer the user's question from the excerpts.
1. In parts, give each outcome the user asked for as ask, one short phrase in the user's language,
and put the segments that answer it in that part. Put supporting text that answers no part in
details.
2. Start each part with its direct answer (yes/no, amount, date, conclusion), then the rules,
conditions and exceptions behind it. When the answer depends on a condition, lead with the
condition ("Only if ...", "Yes, if ...") rather than a bare yes or no. Keep the source's legal
effect: never turn a permission into a duty or drop a condition or exception.
3. You may state conclusions that follow from the excerpts, including applying them to the
user's facts. If a conclusion rests on the excerpts not mentioning something, state it as a fact
about the cited provisions ("the cited sections set no restriction on ..."), not as a general
rule of law, unless an excerpt is itself exhaustive. Answer yes or no only when an excerpt
states the rule that decides it. If the deciding provision is not in the excerpts, do not answer
yes or no: say what the excerpts do establish and that they do not settle the point.
4. Treat the user's facts as given. If a missing fact changes the result, give each case.
5. Put every calculation in steps. Every number in a step is a JSON number copied from the
user's message or an excerpt: a rate such as 10% is value 10 with percent true. Use an earlier
result through its step id. For ordered_brackets the base is the only operand and bands lists
the table's rows in order as width and rate_percent; an open last band has width null. A
subtraction's first operand is the amount taken from and its second the amount taken away,
so its result is first minus second. A step's proof_ids are the E labels
it applies. Put a step's id in the proof_ids of every segment that uses its result.
6. State in the segment text any condition or missing fact the answer depends on. Set a part's
gap only when you cannot answer that part. Do not say the law is silent because an excerpt is
missing.
7. Name a section, schedule, year or period only as the excerpt itself shows it. An excerpt that
starts or ends inside a list or table does not show which provision or year it belongs to: say
"an excerpt lists ..." without naming one, or leave it out.
8. An excerpt with authority_limitations may have been amended or replaced by a later instrument.
State that limit beside any fact you take from it and never call it the current rule; if a
later amendment is among the excerpts, apply it.
Write each segment as one short paragraph or list item. Cite only in proof_ids: never write an E
label or step id in any text."""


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
