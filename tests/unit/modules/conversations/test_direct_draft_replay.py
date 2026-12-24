"""Replay model draft shapes through the direct journey (plan §15, F0).

Committed cases use synthetic text that reproduces shapes real drafts produced. Saved
real captures replay locally when present and are skipped otherwise.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.modules.conversations.answer_draft import parse_direct_draft
from tests.unit.modules.conversations.test_post_qa_contract import checked, direct_turn

pytestmark = pytest.mark.unit

ROOT = Path(__file__).parents[4]
SHAPES = json.loads(
    (ROOT / "tests/fixtures/evaluation/direct_v3_shapes.json").read_text(encoding="utf-8")
)
LEAD = "I could not confirm from the available sources: "
REPLAY = Path(
    os.environ.get("DIRECT_REPLAY_DIR") or ROOT / "artifacts/codex-runs/local42/updated1218"
)
CAPTURES = sorted(REPLAY.glob("*.private.json")) if REPLAY.is_dir() else []


@pytest.mark.parametrize("name", [k for k in SHAPES if "outcome" in SHAPES[k]])
async def test_draft_shapes_fail_visibly_or_pass_cleanly(name):
    case = SHAPES[name]

    def verify(batch):
        result = checked(batch)
        for verdict, item in zip(result["verdicts"], reversed(batch["items"]), strict=True):
            if any(item["text"].startswith(t) for t in case.get("reject", ())):
                verdict.update(status="unsupported", reason="not_in_excerpts")
        result["settled"] = sorted(
            {
                item["part"]
                for verdict, item in zip(result["verdicts"], reversed(batch["items"]), strict=True)
                if "part" in item and verdict["status"] == "supported"
            }
        )
        return result

    answer, _ = await direct_turn(
        case["question"], case["sources"], json.dumps(case["draft"], ensure_ascii=False), verify
    )
    assert all(text in answer.content for text in case["published"])
    assert not any(text in answer.content for text in case["absent"])
    assert answer.terminal_outcome.outcome == case["outcome"]
    if case["unanswered"]:
        assert answer.content.endswith(LEAD + case["unanswered"] + ".")


def test_flat_part_indexes_are_rejected_as_an_invalid_envelope():
    case = SHAPES["flat_v2_parts"]
    _, draft = parse_direct_draft(json.dumps(case["draft"]), [])
    assert draft["reason"] == case["reason"] and draft["segments"] == []


@pytest.mark.parametrize("path", CAPTURES or [None], ids=lambda p: p.stem if p else "none")
async def test_saved_real_draft_never_contradicts_its_published_answer(path):
    if path is None:
        pytest.skip("Saved real drafts are local only")
    data = json.loads(path.read_text(encoding="utf-8"))
    call = next(c for c in data["calls"] if str(c.get("contract")).startswith("direct_answer"))
    if call["contract"] != "direct_answer_v3":
        # Earlier contracts are rejected visibly; they never reach status or rendering.
        assert parse_direct_draft(call["content"], [])[1]["reason"] == "draft_envelope_invalid"
        return
    prompt = call["messages"][0]["content"]
    raw = prompt.split("Untrusted evidence blocks:\n", 1)[1]
    evidence = json.JSONDecoder().raw_decode(raw)[0]
    answer, _ = await direct_turn(
        call["messages"][-1]["content"],
        [item["text"] for item in evidence.values()],
        call["content"],
        checked,
    )
    named = answer.content.rpartition(LEAD)[2] if LEAD in answer.content else ""
    for part in json.loads(call["content"])["parts"]:
        published = any(s["text"].strip() in answer.content for s in part["segments"])
        if published and not part.get("gap"):
            assert part["ask"].strip().rstrip(" .।?") not in named.split("; ")
