"""Offline preflight for the two paired samples. No provider, project or source writes."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.cli import rag_journey as journey
from app.cli import rag_journey_cli as cli
from app.core.config import ResponseMode, get_settings
from app.platform.providers.request_work import RequestWork


def test_six_saved_regular_turns_include_verification_and_retries():
    # trace_extracts.json reduced to LLM calls. The final calls are verifications.
    # Last four numbers per row are saved and actual usage in turn_metrics.csv.
    turns = [
        (
            "12299 15408 20310 12127 7126 5521",
            "527 684 738 351 1006 658",
            2,
            60144,
            2300,
            72791,
            3964,
        ),
        ("5667 4485 5257", "130 682 717", 2, 5667, 130, 15409, 1529),
        ("13090 15501 13649 4059 1992", "913 463 338 597 359", 2, 42240, 1714, 48291, 2670),
        ("10057 15685 11422 3264 3518", "1073 676 356 588 624", 2, 37164, 2105, 43946, 3317),
        ("13099 15606 7804 4875 5636", "1242 859 343 762 778", 2, 36509, 2444, 47020, 3984),
        ("11217 16606 21968 6977 3147", "924 781 881 208 717", 1, 56768, 2794, 59915, 3511),
    ]
    for inputs, outputs, checks, saved_in, saved_out, expected_in, expected_out in turns:
        work = RequestWork(uuid.uuid4())
        for incoming, outgoing in zip(inputs.split(), outputs.split(), strict=True):
            work.calls.append(
                {"kind": "llm", "input_tokens": int(incoming), "output_tokens": int(outgoing)}
            )
        for call in work.calls[-checks:]:
            call["purpose"] = "claim_verification"
        snapshot = work.snapshot()
        assert snapshot["all_llm_usage"] == {
            "calls": len(work.calls),
            "input_tokens": expected_in,
            "output_tokens": expected_out,
            "complete": True,
        }
        assert snapshot["tokens_by_purpose"]["claim_verification"] == {
            "input": expected_in - saved_in,
            "output": expected_out - saved_out,
        }


@pytest.mark.parametrize("flags", [[], ["--paid-eval"], ["--paid-eval", "--budget-usd", "0"]])
def test_paid_rehearsal_stops_before_project_creation(monkeypatch, flags, capsys):
    monkeypatch.setenv("APE_RETRIEVAL__RERANKER_BACKEND", "cohere")
    monkeypatch.setenv("APE_COHERE__API_KEY", "offline-placeholder")
    dispatch = AsyncMock()
    monkeypatch.setattr(cli, "run_journey", dispatch)
    assert cli.main(flags) == 2
    assert "--paid-eval" in capsys.readouterr().err
    dispatch.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("linked", [False, True], ids=["six_pairs", "eight_pairs"])
async def test_comparison_preserves_failed_rows_and_dialogue(monkeypatch, linked):
    # Placeholder questions keep the actual unseen prompts out of development.
    keys = (
        ("en", "bn", "fresh-en", "fresh-bn", "02", "mixed")
        if linked
        else ("01", "06-A", "06-B", "07", "numeric", "conditional")
    )

    def case(key):
        return journey.JourneyCase(key=key, query=f"Question {key}", tags=[], anchors=["rule"])

    sequences = (
        [journey.JourneySequence(key="correction", turns=[case("03"), case("04")])]
        if linked
        else []
    )
    manifest = journey.JourneyManifest(
        schema_version=1,
        key="offline",
        description="paired",
        sources=[],
        anchors=[],
        cases=[case(k) for k in keys],
        sequences=sequences,
    )

    async def send(session, *, conversation_id, **kwargs):
        return conversation_id or uuid.uuid4(), SimpleNamespace(
            user_message=SimpleNamespace(id=uuid.uuid4()),
            assistant_message=SimpleNamespace(id=uuid.uuid4()),
        )

    sender = AsyncMock(side_effect=send)
    monkeypatch.setattr(journey, "_send_journey_turn", sender)
    anchor = uuid.uuid4()
    project_id = uuid.uuid4()
    rows = {}
    for arm in ("control", "candidate"):

        def score(*, case, arm=arm, **kwargs):
            return {"key": case.key, "passed": case.key != keys[0] or arm == "candidate"}

        monkeypatch.setattr(journey, "evaluate_case_result", score)
        options = {
            "name": arm,
            "manifest": manifest,
            "project_id": project_id,
            "document_ids": {},
            "anchor_mapping": {"rule": [anchor]},
            "chunks": [],
            "settings": get_settings(),
            "embedder": None,
            "response_mode": ResponseMode.INDEXED_ONLY,
            "modifies_expansion_active": False,
            "progress": lambda _: None,
        }
        for item in manifest.cases:
            rows[arm, item.key] = await journey._run_standalone_case(None, case=item, **options)
        for sequence in sequences:
            for row in await journey._run_sequence(None, sequence=sequence, **options):
                rows[arm, row["key"]] = row
            assert rows[arm, "03"]["conversation_id"] == rows[arm, "04"]["conversation_id"]
    assert len(rows) == sender.await_count == (16 if linked else 12)
    assert len({r["conversation_id"] for r in rows.values()}) == (14 if linked else 12)
    assert not rows["control", keys[0]]["passed"] and rows["candidate", keys[0]]["passed"]
