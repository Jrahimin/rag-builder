# Provider output contracts

Structured output is a syntax contract followed by local schema and factual
verification. Explicit declarations in `llm.schema_capabilities` take precedence.
They bind provider, model, credential-free endpoint hash, schema mode, reviewer,
evidence hash and capability revision.

The official OpenAI endpoint at `https://api.openai.com` with `gpt-6-luna`
uses strict JSON Schema for `direct_answer_v3` and `direct_verdicts_v2`
(prompt `v58`). The draft has `parts{ask, segments, gap}`, `details` and
`steps{id, label, operation, operands{value, percent, step}, bands{width, rate_percent},
result, proof_ids}`. Step numbers are JSON numbers. Segment `proof_ids` hold excerpt
labels and/or step IDs. Each step cites at least one excerpt. Code recomputes every step and checks operand provenance before the
verifier runs. A verdict is `{id, status, reason, labels}`, where `status` is
`supported` or `unsupported`; the verifier no longer reports completeness.
Completeness comes from which of the draft's parts have a published segment. Calculation and comparison
drafts use the same contract. Direct generation receives project instructions.
Verification uses the resolved scope, items and all selected evidence without
repeating project writing instructions. See `conversation_module.md` for the step checks.
The v1 and v2 contracts were exercised with real generation and verification;
answer v3 has not yet been run against a live provider.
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
