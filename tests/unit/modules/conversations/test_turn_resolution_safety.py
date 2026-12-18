"""Adversarial provenance and scope checks for bounded turn resolution."""

import uuid
from datetime import UTC, date, datetime

import pytest

from app.modules.conversations.turn_resolution import (
    BindingReference,
    CitationIdentity,
    EffectiveSnapshot,
    HistoryMessage,
    ReferenceBinding,
    RequestFilters,
    TemporalIntent,
    TurnResolution,
    TurnResolutionError,
    TurnResolutionInput,
    effective_retrieval_inputs,
    parameter_bindings_match,
    parameter_values_match,
    resolve_effective_as_of,
    validate_keeping_parts,
    validate_turn_resolution,
)

pytestmark = pytest.mark.unit
REFERENCE = datetime(2026, 8, 1, tzinfo=UTC)


def _payload(content="Use that amount.", history=(), citations=()):
    return TurnResolutionInput(
        current_message_id=uuid.uuid4(),
        current_message=content,
        history=list(history),
        citation_metadata=list(citations),
        reference_time=REFERENCE,
    )


def _resolution(bindings=(), **kwargs):
    return TurnResolution(
        outcome="resolved",
        relation="follow_up",
        effective_question="Calculate the fee.",
        active_bindings=list(bindings),
        **kwargs,
    )


@pytest.mark.parametrize("period", ["2026-27", "2026\u201327", "2026-2027"])
def test_resolver_cannot_invent_assessment_year(period: str) -> None:
    payload = _payload("What is the current tax rebate rate?")
    resolution = TurnResolution(
        outcome="resolved",
        relation="follow_up",
        effective_question=f"What is the tax rebate rate for assessment year {period}?",
    )
    with pytest.raises(TurnResolutionError, match="unattested period"):
        validate_turn_resolution(resolution, payload)


def test_explicit_historical_year_survives_rewrite_and_punctuation_change() -> None:
    payload = _payload("What was the tax rebate rate for assessment year 2024\u201325?")
    resolution = TurnResolution(
        outcome="resolved",
        relation="follow_up",
        effective_question="What was the tax rebate rate for assessment year 2024-2025?",
    )
    assert validate_turn_resolution(resolution, payload).effective_question == (
        "What was the tax rebate rate for assessment year 2024-2025?"
    )


@pytest.mark.parametrize(
    ("question", "rewrite"),
    [
        ("What was the rebate rate in 2024?", "What was the rebate rate in 2026?"),
        ("২০২৪ সালে রেয়াতের হার কত?", "২০২৬ সালে রেয়াতের হার কত?"),
        ("What was the rate for AY 2024-25?", "What was the rate for FY 2024-25?"),
        ("করবর্ষ ২০২৪-২৫ এর হার কত?", "অর্থবছর ২০২৪-২৫ এর হার কত?"),
    ],
)
def test_explicit_historical_period_kind_and_year_survive_rewrite(
    question: str, rewrite: str
) -> None:
    with pytest.raises(TurnResolutionError, match="drops or substitutes"):
        validate_turn_resolution(
            TurnResolution(outcome="resolved", relation="follow_up", effective_question=rewrite),
            _payload(question),
        )


def test_project_period_policy_can_authorize_rewritten_year() -> None:
    payload = _payload("What is the current tax rebate rate?").model_copy(
        update={"domain_instructions": "Use assessment year 2026\u201327 as the default."}
    )
    resolution = TurnResolution(
        outcome="resolved",
        relation="follow_up",
        effective_question="What is the tax rebate rate for assessment year 2026-2027?",
    )
    assert validate_turn_resolution(resolution, payload).effective_question.endswith("2026-2027?")


@pytest.mark.parametrize(
    "effective_question",
    [
        "What was the tax rebate rate for assessment year 2026-27?",
        "What was the tax rebate rate?",
    ],
)
def test_explicit_user_year_outranks_conflicting_project_default(
    effective_question: str,
) -> None:
    payload = _payload("What was the tax rebate rate for assessment year 2024-25?").model_copy(
        update={"domain_instructions": "Default to assessment year 2026-27."}
    )
    resolution = TurnResolution(
        outcome="resolved",
        relation="follow_up",
        effective_question=effective_question,
    )
    with pytest.raises(TurnResolutionError, match="drops or substitutes"):
        validate_turn_resolution(resolution, payload)


def test_explicit_user_year_rejects_conflicting_history_period_binding() -> None:
    previous_id = uuid.uuid4()
    payload = _payload(
        "What was the tax rebate rate for assessment year 2024-25?",
        history=[
            HistoryMessage(
                id=previous_id,
                role="user",
                content="Use assessment year 2026-27.",
            )
        ],
    )
    resolution = TurnResolution(
        outcome="resolved",
        relation="follow_up",
        effective_question="What was the tax rebate rate for assessment year 2024-25?",
        active_bindings=[
            ReferenceBinding(
                kind="period_date",
                active_value="2026-27",
                origin="user_literal",
                references=[
                    BindingReference(
                        message_id=previous_id,
                        role="user",
                        excerpt="2026-27",
                    )
                ],
            )
        ],
    )
    with pytest.raises(TurnResolutionError, match="Prior period binding conflicts"):
        validate_turn_resolution(resolution, payload)


@pytest.mark.parametrize(
    "effective_question",
    [
        "What was the rate for assessment year 2026?",
        "What was the rate?",
    ],
)
def test_single_named_assessment_year_cannot_be_changed_or_dropped(
    effective_question: str,
) -> None:
    payload = _payload("What was the rate for AY 2024?").model_copy(
        update={"domain_instructions": "Default to AY 2026."}
    )
    resolution = TurnResolution(
        outcome="resolved",
        relation="follow_up",
        effective_question=effective_question,
    )
    with pytest.raises(TurnResolutionError, match="drops or substitutes"):
        validate_turn_resolution(resolution, payload)


def test_model_cannot_invent_single_named_assessment_year() -> None:
    payload = _payload("What is the current rate?")
    resolution = TurnResolution(
        outcome="resolved",
        relation="follow_up",
        effective_question="What is the rate for AY 2026?",
    )
    with pytest.raises(TurnResolutionError, match="unattested period"):
        validate_turn_resolution(resolution, payload)


def test_year_range_parser_excludes_iso_dates_and_handles_century_rollover() -> None:
    from app.modules.conversations.turn_resolution import extract_year_ranges

    assert extract_year_ranges("as of 2024-01-01") == set()
    assert extract_year_ranges("assessment year 1999-00") == {(1999, 2000)}


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("-7500", "7500"),
        ("75.00", "7500"),
        ("10%", "10"),
        ("BDT 7500", "USD 7500"),
        ("10 hours", "10 days"),
        ("2025-01-01", "2025-10-1"),
    ],
)
def test_parameter_matching_preserves_meaning(left, right):
    assert not parameter_values_match(left, right)


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("BDT 6,000", "6000"),
        ("6,000", "BDT 6,000"),
        ("৭৫,\u09e6\u09e6\u09e6 টাকা", "75000"),
        ("90,000", "90000"),
    ],
)
def test_parameter_bindings_match_equivalent_amounts(left, right):
    assert parameter_bindings_match(left, right)


def test_parameter_bindings_do_not_treat_conflicting_currencies_as_equal():
    assert not parameter_bindings_match("BDT 6,000", "USD 6,000")


@pytest.mark.parametrize(
    ("literal", "invented"),
    [
        ("-7,500", "7500"),
        ("\u22127,500", "7500"),
        ("10\u066b5", "10"),
        ("75.00", "7500"),
        ("75000", "7500"),
        ("10%", "10"),
        ("BDT 7500", "USD 7500"),
        ("10 hours", "10 days"),
    ],
)
def test_existing_reference_does_not_authorize_changed_value(literal, invented):
    payload = _payload(f"Use {literal}.")
    with pytest.raises(TurnResolutionError, match="Active value"):
        validate_turn_resolution(
            _resolution(
                [
                    ReferenceBinding(
                        kind="scenario_parameter",
                        active_value=invented,
                        origin="user_literal",
                        references=[
                            BindingReference(
                                message_id=payload.current_message_id,
                                role="user",
                                excerpt=literal,
                            )
                        ],
                    )
                ]
            ),
            payload,
        )


def test_unicode_correction_accepts_new_operand_without_old_operand():
    correction = "\u09ef\u09e6,\u09e6\u09e6\u09e6, not \u09ed\u09eb,\u09e6\u09e6\u09e6"
    payload = _payload(f"Use {correction}.")
    validated = validate_turn_resolution(
        _resolution(
            [
                ReferenceBinding(
                    kind="scenario_parameter",
                    active_value="90,000",
                    origin="user_literal",
                    references=[
                        BindingReference(
                            message_id=payload.current_message_id,
                            role="user",
                            excerpt=correction,
                        )
                    ],
                )
            ]
        ),
        payload,
    )
    assert [item.active_value for item in validated.active_bindings] == ["90,000"]


@pytest.mark.parametrize("kind", ["exact_date", "day_before_identified_date"])
@pytest.mark.parametrize("origin", ["user_literal", "user_adopted", "request_as_of"])
def test_claimed_origin_cannot_authorize_unreferenced_date(kind, origin):
    snapshot = resolve_effective_as_of(
        request_as_of=None,
        temporal_intent=TemporalIntent(
            kind=kind,
            anchor_date=date(2025, 6, 1),
            requires_snapshot=True,
            snapshot_origin=origin,
        ),
        bindings=[
            ReferenceBinding(
                kind="period_date",
                active_value="2026-07-01",
                origin="user_literal",
                references=[BindingReference(message_id=uuid.uuid4(), role="user")],
            )
        ],
        reference_time=REFERENCE,
    )
    assert snapshot.clarify and snapshot.as_of is None


@pytest.mark.parametrize("user_position", ["missing", "before"])
def test_adoption_requires_a_later_user_instruction(user_position):
    earlier_user, assistant = uuid.uuid4(), uuid.uuid4()
    payload = _payload(
        "Was that correct?",
        history=[
            HistoryMessage(id=earlier_user, role="user", content="Use that amount."),
            HistoryMessage(id=assistant, role="assistant", content="7500 or 9000"),
        ],
    )
    refs = [BindingReference(message_id=assistant, role="assistant", excerpt="7500")]
    if user_position == "before":
        refs.append(BindingReference(message_id=earlier_user, role="user", excerpt="Use that"))
    with pytest.raises(TurnResolutionError, match=r"user.*instruction"):
        validate_turn_resolution(
            _resolution(
                [
                    ReferenceBinding(
                        kind="scenario_parameter",
                        active_value="7500",
                        origin="user_adopted_assistant",
                        references=refs,
                    )
                ]
            ),
            payload,
        )


@pytest.mark.parametrize("field", ["content", "source_effective_from"])
def test_citation_references_validate_the_actual_field(field):
    assistant = uuid.uuid4()
    payload = _payload(
        "Compare those sources.",
        history=[
            HistoryMessage(id=assistant, role="assistant", content="The policy applies."),
        ],
        citations=[CitationIdentity(message_id=assistant, source_published_date=date(2025, 6, 1))],
    )
    with pytest.raises(TurnResolutionError, match=r"[Cc]itation"):
        validate_turn_resolution(
            _resolution(
                [
                    ReferenceBinding(
                        kind="period_date",
                        active_value="2025-06-01",
                        origin="citation_reference",
                        references=[
                            BindingReference(
                                message_id=assistant,
                                role="assistant",
                                field="citation",
                                citation_field=field,
                            )
                        ],
                    )
                ]
            ),
            payload,
        )


@pytest.mark.parametrize("adopted", [True, False])
def test_citation_date_needs_explicit_adoption_to_authorize_snapshot(adopted):
    assistant = uuid.uuid4()
    payload = _payload(
        "Use that publication date.",
        history=[
            HistoryMessage(id=assistant, role="assistant", content="The policy applies."),
        ],
        citations=[CitationIdentity(message_id=assistant, source_published_date=date(2025, 6, 1))],
    )
    refs = [
        BindingReference(
            message_id=assistant,
            role="assistant",
            field="citation",
            citation_field="source_published_date",
            excerpt="2025-06-01",
        )
    ]
    if adopted:
        refs.append(
            BindingReference(
                message_id=payload.current_message_id,
                role="user",
                excerpt="Use that publication date",
            )
        )
    resolution = validate_turn_resolution(
        _resolution(
            [
                ReferenceBinding(
                    kind="period_date",
                    active_value="2025-06-01",
                    origin="user_adopted_assistant" if adopted else "citation_reference",
                    references=refs,
                )
            ],
            temporal_intent=TemporalIntent(
                kind="exact_date",
                anchor_date=date(2025, 6, 1),
                requires_snapshot=True,
                snapshot_origin="user_literal",  # An asserted origin never grants authority.
            ),
        ),
        payload,
    )
    snapshot = resolve_effective_as_of(
        request_as_of=None,
        temporal_intent=resolution.temporal_intent,
        bindings=resolution.active_bindings,
        reference_time=REFERENCE,
    )
    assert snapshot.as_of == (datetime(2025, 6, 1, tzinfo=UTC) if adopted else None)
    assert snapshot.clarify is not adopted


def test_request_filters_are_authoritative_and_not_sticky():
    filters = RequestFilters(
        document_id=uuid.uuid4(),
        metadata_filter={"source": "expense_policy_2025"},
        as_of=datetime(2025, 6, 1, tzinfo=UTC),
    )
    for current in (filters, RequestFilters()):
        inputs = effective_retrieval_inputs(
            original_message="Compare the shares.",
            resolution=_resolution(),
            request_filters=current,
            snapshot=EffectiveSnapshot(),
        )
        assert inputs.document_id == current.document_id
        assert inputs.metadata_filter == current.metadata_filter
        assert inputs.as_of == current.as_of


@pytest.mark.parametrize(
    "message",
    [
        "Answer only from the active corpus.",
        "Use only the uploaded documents for this answer.",
        "Using only indexed project documents, explain the filing rule.",
        "Do not guess, answer only from the active corpus.",
        "Do not guess and use only the uploaded documents.",
        "শুধু সক্রিয় কর্পাস থেকে উত্তর দিন।",
        "শুধুমাত্র আপলোড করা নথি ব্যবহার করে উত্তর দিন।",
    ],
)
def test_explicit_message_source_restrictions_suppress_web_for_one_turn(message: str):
    inputs = effective_retrieval_inputs(
        original_message=message,
        resolution=_resolution(),
        request_filters=RequestFilters(),
        snapshot=EffectiveSnapshot(),
    )

    assert inputs.suppress_web is True
    assert inputs.requested_source_scope == "project_default"
    assert inputs.effective_source_scope == "indexed_only"
    assert inputs.source_scope_origin == "user_message"


def test_negated_message_source_restriction_keeps_project_default():
    inputs = effective_retrieval_inputs(
        original_message="Do not limit yourself to the corpus; use current web sources too.",
        resolution=_resolution(),
        request_filters=RequestFilters(),
        snapshot=EffectiveSnapshot(),
    )

    assert inputs.suppress_web is False
    assert inputs.effective_source_scope == "project_default"


def test_unrelated_negation_does_not_cancel_later_source_clause():
    inputs = effective_retrieval_inputs(
        original_message="Do not guess; answer only from the active corpus.",
        resolution=_resolution(),
        request_filters=RequestFilters(),
        snapshot=EffectiveSnapshot(),
    )

    assert inputs.suppress_web is True
    assert inputs.source_scope_origin == "user_message"


@pytest.mark.parametrize(
    "message",
    [
        "Do not limit yourself to the corpus; use current web sources too.",
        "শুধু কর্পাস থেকে উত্তর দেবেন না; প্রয়োজনে ওয়েব ব্যবহার করুন।",
    ],
)
def test_real_source_scope_negation_is_not_a_restriction(message: str):
    inputs = effective_retrieval_inputs(
        original_message=message,
        resolution=_resolution(),
        request_filters=RequestFilters(),
        snapshot=EffectiveSnapshot(),
    )

    assert inputs.suppress_web is False


def test_api_indexed_only_scope_cannot_be_relaxed_by_message_text():
    inputs = effective_retrieval_inputs(
        original_message="Do not limit yourself to the corpus.",
        resolution=_resolution(),
        request_filters=RequestFilters(source_scope="indexed_only"),
        snapshot=EffectiveSnapshot(),
    )

    assert inputs.suppress_web is True
    assert inputs.requested_source_scope == "indexed_only"
    assert inputs.effective_source_scope == "indexed_only"
    assert inputs.source_scope_origin == "request"


def test_ordinary_temporal_words_are_not_scenario_quantities():
    payload = _payload("What was the rate before that?")
    validated = validate_turn_resolution(
        TurnResolution(
            outcome="resolved",
            relation="follow_up",
            effective_question=(
                "What investment rebate rate applied before that year under the Finance Act?"
            ),
        ),
        payload,
    )
    assert validated.outcome.value == "resolved"


def test_adoption_rewrite_may_keep_assistant_currency_display():
    assistant = uuid.uuid4()
    payload = _payload(
        "Use that rebate amount as my next eligible investment. "
        "What rebate applies under the current rule?",
        history=[
            HistoryMessage(id=assistant, role="assistant", content="The rebate is BDT 6,000."),
        ],
    )
    validated = validate_turn_resolution(
        TurnResolution(
            outcome="resolved",
            relation="follow_up",
            effective_question=(
                "What rebate applies to eligible investment of BDT 6,000 under the current rule?"
            ),
            active_bindings=[
                ReferenceBinding(
                    kind="scenario_parameter",
                    active_value="6,000",
                    origin="user_adopted_assistant",
                    references=[
                        BindingReference(
                            message_id=assistant,
                            role="assistant",
                            excerpt="BDT 6,000",
                        ),
                        BindingReference(
                            message_id=payload.current_message_id,
                            role="user",
                            excerpt="Use that rebate amount",
                        ),
                    ],
                )
            ],
        ),
        payload,
    )
    assert [item.active_value for item in validated.active_bindings] == ["6,000"]


def test_adoption_rewrite_cannot_introduce_unbound_rate():
    assistant = uuid.uuid4()
    payload = _payload(
        "Use that rebate amount as my next eligible investment. "
        "What rebate applies under the current rule?",
        history=[
            HistoryMessage(id=assistant, role="assistant", content="The rebate is BDT 6,000."),
        ],
    )
    with pytest.raises(TurnResolutionError, match="parameter-like") as caught:
        validate_turn_resolution(
            TurnResolution(
                outcome="resolved",
                relation="follow_up",
                effective_question="What rebate applies to eligible investment of 6,000 at 10%?",
                active_bindings=[
                    ReferenceBinding(
                        kind="scenario_parameter",
                        active_value="6,000",
                        origin="user_adopted_assistant",
                        references=[
                            BindingReference(
                                message_id=assistant,
                                role="assistant",
                                excerpt="BDT 6,000",
                            ),
                            BindingReference(
                                message_id=payload.current_message_id,
                                role="user",
                                excerpt="Use that rebate amount",
                            ),
                        ],
                    )
                ],
            ),
            payload,
        )
    assert caught.value.code == "mutated_effective_question"
    assert caught.value.field == "effective_question"


def test_correction_rewrite_may_mention_discarded_history_amount():
    assistant = uuid.uuid4()
    payload = _payload(
        "Recalculate using 90,000, not that amount.",
        history=[
            HistoryMessage(id=assistant, role="assistant", content="The rebate is BDT 6,000."),
        ],
    )
    validated = validate_turn_resolution(
        TurnResolution(
            outcome="resolved",
            relation="correction",
            effective_question="What rebate applies to 90,000 instead of 6,000?",
            active_bindings=[
                ReferenceBinding(
                    kind="scenario_parameter",
                    active_value="90,000",
                    origin="user_literal",
                    references=[
                        BindingReference(
                            message_id=payload.current_message_id,
                            role="user",
                            excerpt="90,000",
                        )
                    ],
                )
            ],
        ),
        payload,
    )
    assert [item.active_value for item in validated.active_bindings] == ["90,000"]


def test_correction_may_keep_conversation_currency_on_new_amount():
    payload = _payload("Recalculate using 90,000, not that amount.")
    validated = validate_turn_resolution(
        TurnResolution(
            outcome="resolved",
            relation="correction",
            effective_question="What rebate applies to BDT 90,000?",
            active_bindings=[
                ReferenceBinding(
                    kind="scenario_parameter",
                    active_value="BDT 90,000",
                    origin="user_literal",
                    references=[
                        BindingReference(
                            message_id=payload.current_message_id,
                            role="user",
                            excerpt="90,000",
                        )
                    ],
                )
            ],
        ),
        payload,
    )
    assert [item.active_value for item in validated.active_bindings] == ["BDT 90,000"]


def test_correction_cannot_substitute_currency():
    payload = _payload("Recalculate using BDT 90,000.")
    with pytest.raises(TurnResolutionError) as caught:
        validate_turn_resolution(
            TurnResolution(
                outcome="resolved",
                relation="correction",
                effective_question="What rebate applies to USD 90,000?",
                active_bindings=[
                    ReferenceBinding(
                        kind="scenario_parameter",
                        active_value="USD 90,000",
                        origin="user_literal",
                        references=[
                            BindingReference(
                                message_id=payload.current_message_id,
                                role="user",
                                excerpt="BDT 90,000",
                            )
                        ],
                    )
                ],
            ),
            payload,
        )
    assert caught.value.code in {"value_not_in_reference", "mutated_effective_question"}


def test_short_source_phrase_is_present_in_user_reply():
    payload = _payload("The 2023 Act rate.")
    validated = validate_turn_resolution(
        TurnResolution(
            outcome="resolved",
            relation="follow_up",
            effective_question="What rebate rate applies under the 2023 Act?",
            active_bindings=[
                ReferenceBinding(
                    kind="source",
                    active_value="2023 Act",
                    origin="user_literal",
                    references=[
                        BindingReference(
                            message_id=payload.current_message_id,
                            role="user",
                            excerpt="2023 Act",
                        )
                    ],
                )
            ],
        ),
        payload,
    )
    assert [item.active_value for item in validated.active_bindings] == ["2023 Act"]


def test_catalog_title_is_not_a_user_literal_source():
    payload = _payload("The 2023 Act rate.")
    with pytest.raises(TurnResolutionError) as caught:
        validate_turn_resolution(
            TurnResolution(
                outcome="resolved",
                relation="follow_up",
                effective_question="What rebate rate applies under the 2023 Act?",
                active_bindings=[
                    ReferenceBinding(
                        kind="source",
                        active_value="APE Synthetic Income Tax Act 2023",
                        origin="user_literal",
                        references=[
                            BindingReference(
                                message_id=payload.current_message_id,
                                role="user",
                                excerpt="2023 Act",
                            )
                        ],
                    )
                ],
            ),
            payload,
        )
    assert caught.value.code == "value_not_in_reference"


def test_unicode_correction_rewrite_matches_literal_digits():
    payload = _payload("এখন ৭৫,\u09e6\u09e6\u09e6 টাকা ব্যবহার করুন। রিবেট কত?")
    validated = validate_turn_resolution(
        TurnResolution(
            outcome="resolved",
            relation="correction",
            effective_question="What rebate applies to 75,000?",
            active_bindings=[
                ReferenceBinding(
                    kind="scenario_parameter",
                    active_value="৭৫,\u09e6\u09e6\u09e6",
                    origin="user_literal",
                    references=[
                        BindingReference(
                            message_id=payload.current_message_id,
                            role="user",
                            excerpt="৭৫,\u09e6\u09e6\u09e6",
                        )
                    ],
                )
            ],
        ),
        payload,
    )
    assert [item.active_value for item in validated.active_bindings] == ["৭৫,\u09e6\u09e6\u09e6"]


def test_validation_errors_expose_stable_subcodes():
    payload = _payload("Use 7,500.")
    with pytest.raises(TurnResolutionError) as caught:
        validate_turn_resolution(
            _resolution(
                [
                    ReferenceBinding(
                        kind="scenario_parameter",
                        active_value="9,000",
                        origin="user_literal",
                        references=[
                            BindingReference(
                                message_id=payload.current_message_id,
                                role="user",
                                excerpt="7,500",
                            )
                        ],
                    )
                ]
            ),
            payload,
        )
    assert caught.value.code == "value_not_in_reference"
    assert caught.value.field == "active_bindings[0].active_value"


def test_complete_question_drops_stale_scenario_amount():
    history_id = uuid.uuid4()
    payload = _payload(
        "What rebate applies to eligible investment under the current rule?",
        history=[HistoryMessage(id=history_id, role="user", content="Use 75,000.")],
    )
    validated = validate_turn_resolution(
        TurnResolution(
            outcome="resolved",
            relation="follow_up",
            effective_question="What rebate applies to eligible investment under the current rule?",
            active_bindings=[
                ReferenceBinding(
                    kind="scenario_parameter",
                    active_value="75,000",
                    origin="user_literal",
                    references=[
                        BindingReference(
                            message_id=history_id,
                            role="user",
                            excerpt="75,000",
                        )
                    ],
                )
            ],
        ),
        payload,
    )
    assert validated.active_bindings == []


def test_anaphora_keeps_adopted_amount():
    assistant = uuid.uuid4()
    payload = _payload(
        "Use that rebate amount as my next eligible investment. What rebate applies?",
        history=[
            HistoryMessage(id=assistant, role="assistant", content="The rebate is BDT 6,000.")
        ],
    )
    validated = validate_turn_resolution(
        TurnResolution(
            outcome="resolved",
            relation="follow_up",
            effective_question="What rebate applies to eligible investment of BDT 6,000?",
            active_bindings=[
                ReferenceBinding(
                    kind="scenario_parameter",
                    active_value="BDT 6,000",
                    origin="user_adopted_assistant",
                    references=[
                        BindingReference(
                            message_id=assistant,
                            role="assistant",
                            excerpt="BDT 6,000",
                        ),
                        BindingReference(
                            message_id=payload.current_message_id,
                            role="user",
                            excerpt="Use that rebate amount",
                        ),
                    ],
                )
            ],
        ),
        payload,
    )
    assert [item.active_value for item in validated.active_bindings] == ["BDT 6,000"]


def test_meta_followup_keeps_prior_scenario_amount():
    history_id = uuid.uuid4()
    payload = _payload(
        "Explain that more simply.",
        history=[
            HistoryMessage(
                id=history_id,
                role="user",
                content="What rebate applies to 75,000?",
            )
        ],
    )
    validated = validate_turn_resolution(
        TurnResolution(
            outcome="resolved",
            relation="follow_up",
            effective_question="What rebate applies to 75,000?",
            active_bindings=[
                ReferenceBinding(
                    kind="scenario_parameter",
                    active_value="75,000",
                    origin="user_literal",
                    references=[
                        BindingReference(
                            message_id=history_id,
                            role="user",
                            excerpt="75,000",
                        )
                    ],
                )
            ],
        ),
        payload,
    )
    assert [item.active_value for item in validated.active_bindings] == ["75,000"]


def test_correction_drops_replaced_history_amount():
    history_id = uuid.uuid4()
    payload = _payload(
        "এখন ৭৫,\u09e6\u09e6\u09e6 টাকা ব্যবহার করুন। রিবেট কত?",
        history=[HistoryMessage(id=history_id, role="user", content="Use BDT 60,000.")],
    )
    validated = validate_turn_resolution(
        TurnResolution(
            outcome="resolved",
            relation="correction",
            effective_question="What rebate applies to 75,000 eligible investment?",
            active_bindings=[
                ReferenceBinding(
                    kind="scenario_parameter",
                    active_value="60,000",
                    origin="user_literal",
                    references=[
                        BindingReference(
                            message_id=history_id,
                            role="user",
                            excerpt="60,000",
                        )
                    ],
                ),
                ReferenceBinding(
                    kind="scenario_parameter",
                    active_value="৭৫,\u09e6\u09e6\u09e6",
                    origin="user_literal",
                    references=[
                        BindingReference(
                            message_id=payload.current_message_id,
                            role="user",
                            excerpt="৭৫,\u09e6\u09e6\u09e6",
                        )
                    ],
                ),
            ],
        ),
        payload,
    )
    assert [item.active_value for item in validated.active_bindings] == ["৭৫,\u09e6\u09e6\u09e6"]


def test_an_invalid_binding_costs_only_itself():
    """A binding whose value is not in its reference is dropped; the turn keeps its relation."""
    assistant = uuid.uuid4()
    payload = _payload(
        "Show that BDT 6,000 rebate as a table.",
        history=[
            HistoryMessage(id=assistant, role="assistant", content="The rebate is BDT 6,000.")
        ],
    )
    invented = ReferenceBinding(
        kind="scenario_parameter",
        active_value="9,000",
        origin="assistant_reference",
        references=[BindingReference(message_id=assistant, role="assistant", excerpt="BDT 6,000")],
    )
    kept = ReferenceBinding(
        kind="scenario_parameter",
        active_value="6,000",
        origin="assistant_reference",
        references=[BindingReference(message_id=assistant, role="assistant", excerpt="BDT 6,000")],
    )
    resolution = TurnResolution(
        outcome="resolved",
        relation="follow_up",
        effective_question="Show the 9,000 rebate as a table.",
        active_bindings=[invented, kept],
    )
    with pytest.raises(TurnResolutionError):
        validate_turn_resolution(resolution, payload)
    validated, rejected = validate_keeping_parts(resolution, payload)
    assert rejected is not None and rejected.code == "value_not_in_reference"
    assert validated.relation.value == "follow_up"
    assert validated.effective_question == "Show that BDT 6,000 rebate as a table."
    assert [b.active_value for b in validated.active_bindings] == ["6,000"]


def test_structural_resolution_errors_still_fail_the_whole_turn():
    payload = _payload("Use that amount.")
    resolution = _resolution(
        [
            ReferenceBinding(
                kind="scenario_parameter",
                active_value="7,500",
                origin="user_literal",
                references=[
                    BindingReference(message_id=uuid.uuid4(), role="user", excerpt="7,500")
                ],
            )
        ]
    )
    with pytest.raises(TurnResolutionError) as caught:
        validate_keeping_parts(resolution, payload)
    assert caught.value.code == "unknown_message_id"
