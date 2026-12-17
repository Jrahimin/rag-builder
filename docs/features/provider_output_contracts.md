# Provider output contracts

Structured output is a syntax contract followed by local schema and factual
verification. Explicit declarations in `llm.schema_capabilities` take precedence.
They bind provider, model, credential-free endpoint hash, schema mode, reviewer,
evidence hash and capability revision.

The official OpenAI endpoint at `https://api.openai.com` with `gpt-6-luna`
uses strict JSON Schema for `direct_answer_v1` and `direct_verdicts_v1`.
For ordinary factual answers, v54 requests `source_facts` and a nullable
`how_to_decide` item. Each item needs text and at least one proof ID. The parser
also accepts earlier `segments` captures. It passes the items individually to
the same batch verifier. Calculation and comparison drafts still use `segments`.
Direct generation receives project instructions. Verification uses the resolved scope,
claims and evidence without repeating project writing instructions for eligibility questions.
Qualitative comparisons use the ordinary fact schema. Only a requested numerical
difference needs two approved operands. If neither reference resolves and exactly two
assertions are available, the same verifier checks that pair and its order.
A shared period can come from the governing
source heading. Conflicting period kinds or ambiguous schedules prevent a total.
An ordered schedule needs an opening band or a cumulative limit. Repeated opening
bands and missing predecessors invalidate the schedule. Unrelated charges in
separate tables do not supply bands.
Direct monetary scenarios allow ordinary facts or operations on the same turn.
Each operation references supplied inputs, source occurrences or an earlier
result's `assertion_id`. Intervening facts never change a reference. A source
operand repeated in `proof_ids` resolves to its already selected
excerpt. User values and intermediate results are not documentary evidence.
Equivalent valid definitions of a calculation ID count once. Conflicting definitions
leave the ID unresolved. An explicit input alias adds no proof. A referenced
statement restating one unique user amount, currency and role remains a
dependency of the calculation. The verifier receives the computed equations
and independent facts, omitting operations that could not run.
These two compact contracts were exercised with real generation and verification.
Other official OpenAI contracts retain the JSON-object baseline. Custom compatible
endpoints do not inherit it. Unknown pairs use the portable schema prompt.
Gemini and Ollama strict schemas likewise require the exact
configured pair. All fallback outputs still pass the stage's local Pydantic and
semantic/proof validation. There is no hidden capability-error retry loop.

Observed request telemetry records effective purpose, model, reasoning and schema
mode/hash. The application's existing Luna low-reasoning stage policy is retained;
the Codex implementation/review agent setting does not change application routing.
Credentials, URL query secrets, response bodies and hidden reasoning are excluded.
Declarations are captured in new secret-free immutable job snapshots; omitted
legacy declarations default to the portable baseline and are not retroactively
certified. The two direct contracts do not establish support for other schemas.

Controlled offline wire fixtures may explicitly declare JSON-object capability
for an exact endpoint/model pair. Such a fixture declaration does not certify a
vendor endpoint. Strict-schema and fallback tests exercise actual adapter request
bodies, local validation and durable Message provenance using MockTransport only.
