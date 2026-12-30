import asyncio
from contextlib import asynccontextmanager
import json
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.core import answer_jobs, threeway_v2
from app.routers import historyRouter
from services.threeway_v2 import worker
from graphrag3way import settings
from graphrag3way.generate import Generator, normalize_citations


@pytest.mark.parametrize("raw, expected", [
    ("설정합니다 [5].", "설정합니다 [chunk:5]."),
    ("설정합니다 [5][10].", "설정합니다 [chunk:5][chunk:10]."),
    ("설정합니다 [5, 10].", "설정합니다 [chunk:5] [chunk:10]."),
    ("확인하세요[5].", "확인하세요[chunk:5]."),
    ("설정한다 [5,10].", "설정한다 [chunk:5] [chunk:10]."),
    ("설정합니다 [5]. 확인합니다 [10].", "설정합니다 [chunk:5]. 확인합니다 [chunk:10]."),
    ("점검하세요. [5][10]\n확인 → [5]", "점검하세요. [chunk:5][chunk:10]\n확인 → [chunk:5]"),
    ("9.15 mm입니다. [chunk:1]", "9.15 mm입니다. [chunk:1]"),
])
def test_sentence_citations_preserve_prose_and_are_idempotent(raw, expected):
    valid = {"[chunk:1]", "[chunk:5]", "[chunk:10]"}
    assert normalize_citations(raw, valid) == expected
    assert normalize_citations(expected, valid) == expected


@pytest.mark.parametrize("raw", [
    "Parameter [1]. 배열[5]. No. [5].",
    "1. [5].",
    "파라미터 번호 [5].",
    "Check parameter [5].",
    "설정합니다 [5] 다음 항목을 확인합니다.",
    "설정합니다 [5].1",
    "설정합니다 [5][99].",
    "설정합니다 [99, 5].",
    "설정합니다 [5-10].",
    "설정합니다 [5](manual.pdf).",
    "설정합니다 [5][10].\n[10]: manual.pdf",
    "~~~\n설정합니다 [5].\n~~~",
    "예시\n    설정합니다 [5].",
    "예시 `설정합니다 [5]. 다음 문장입니다.`",
])
def test_ambiguous_or_protected_numbers_are_not_citations(raw):
    assert normalize_citations(raw, {"[chunk:1]", "[chunk:5]", "[chunk:10]"}) == raw


def test_reference_return_citation_counts():
    # The last two sentences share a line. Keep repeated citations in the answer.
    groups = ["[5][10]", "[15][18]", "[1]", "[2]", "[3][7][11]", "[7][8]",
              "[7][11]", "[20]", "[7][11]", "[8]", "[12]", "[4][6]", "[4]"]
    raw = "\n".join(f"설정합니다 {g}." for g in groups[:-1]) + f" 필요하지 않습니다 {groups[-1]}."
    stats = {}
    answer = normalize_citations(raw, {f"[chunk:{i}]" for i in range(1, 21)}, stats=stats)
    assert answer == raw.replace("[", "[chunk:")
    assert stats == {
        "candidates": 20, "valid_tags_before": 0, "invalid_tags_before": 0,
        "numeric_groups": 13, "numeric_markers": 21,
        "recovered_before_period": 13, "recovered_at_line_end": 0,
        "unique_after": 14, "format": "nonstandard",
    }


@pytest.fixture
def chat(monkeypatch):
    # The second manual starts at bundle page 11. Some search hits cannot be mapped.
    docs = [
        {"bundle_doc": "a", "filename": "Manual A.pdf", "offset": 0, "pages": 10},
        {"bundle_doc": "b", "filename": "Manual B.pdf", "offset": 10, "pages": 10},
    ]
    model = Mock()
    engine = Generator(SimpleNamespace(), model, scorer=Mock())
    engine.failed = []
    engine.multimodal = SimpleNamespace(chunks=[{"pages": "3"}, {"pages": "10-11"}, {"pages": "15"}])
    engine.collect_vmi = Mock(return_value={
        "V": [
            {"id": "v1", "type": "passage", "content": "0:" + "First excerpt. " * 80 + "End of excerpt."},
            {"id": "v2", "type": "passage", "content": "1:Crosses document boundary"},
            {"id": "v3", "type": "passage", "content": "99:Missing passage"},
        ],
        "M": [{"id": 12, "type": "page", "content": "(page 12) Display diagram",
               "source": {"pages": "12-13", "related_section": "Display", "table_idx": None}}],
        "I": [{"id": "t1", "type": "table", "caption": "Speed", "source": {"page_no": 11},
               "table": {"header": ["Speed"], "rows": [["70"]]}}],
    })
    engine.id_hop = Mock(return_value=[{"id": "d1", "type": "passage", "content": "2:Part excerpt"}])
    engine.unknown_ids = lambda answer, question: ["WRONG-123"] if "WRONG-123" in answer else []
    monkeypatch.setattr(settings, "ID_HOP", 1)
    monkeypatch.setattr(settings, "ID_CHECK", True)
    monkeypatch.setattr(settings, "SOURCE_CHARS", 900)
    monkeypatch.setattr(worker, "generator", lambda _: engine)
    monkeypatch.setattr(worker, "documents", lambda _: docs)
    return model


def test_integrated_draft_keeps_graph_relations_out_of_translation(chat):
    engine = worker.generator(None)
    engine.collect_vmi.return_value = {
        "I": [{"id": "i1", "type": "passage", "content": "0:Exchange requires M61.",
               "i_relations": [("Exchange", "requires", "M61")]}],
    }
    chat.side_effect = ["First draft", "Integrated draft [1]", "Exchange requires M61. [chunk:1]"]

    result = worker.answer(None, "Exchange?")

    _, integrated, final = chat.call_args_list
    assert "<relations_ko>" not in integrated.args[0]
    assert "Relation labels:" not in integrated.args[1]
    assert "Exchange requires M61." in integrated.args[1]
    assert "=== Draft 2 ===\nIntegrated draft\n" in final.args[1]
    assert threeway_v2.answer_metadata(result)["threeway_i_relations"] == [
        {"subject": "Exchange", "predicate": "requires", "object": "M61", "chunk_indices": [1]}
    ]
    assert result["threeway_citation_stats"]["format"] == "standard"


@pytest.mark.parametrize("streaming", [False, True], ids=["ordinary", "stream-and-reload"])
def test_final_citations_match_offered_pdf_pages(chat, streaming, monkeypatch):
    final_prompts = []

    def respond(system, prompt):
        if "=== Draft 1 ===" not in prompt:
            return "Draft"
        final_prompts.append(prompt.split("Question:", 1)[0])
        assert "[chunk:n]" in system
        if len(final_prompts) == 1:
            return "WRONG-123 [chunk:1]"
        return "Display [chunk:2]. Speed [chunk:3]. Display [chunk:2]. [chunk:999]"

    def stream(system, prompt):
        yield respond(system, prompt)

    chat.side_effect = respond
    chat.stream.side_effect = stream
    events = []

    def emit(kind, data):
        events.append({"type": kind, "data": data})

    result = worker.answer(None, "Settings?", emit if streaming else None)
    metadata = threeway_v2.answer_metadata(result)
    chunks = metadata["chunks"]
    assert final_prompts[0] == final_prompts[1]
    blocks = re.split(r"\[chunk:(\d+)\]", final_prompts[1])
    offered = dict(zip(blocks[1::2], blocks[2::2]))
    for index, excerpt in enumerate(["First excerpt.", "Display diagram", "Speed", "Part excerpt"], 1):
        assert excerpt in offered[str(index)]
    assert "Crosses document boundary" not in final_prompts[1]
    assert "Missing passage" not in final_prompts[1]
    assert "End of excerpt." not in final_prompts[1]
    assert chunks[0]["document"].endswith("End of excerpt.")
    assert [(c["index"], c["threeway_branch"], c["metadata"]["page_range"]) for c in chunks] == [
        (1, "V", "3"), (2, "M", "2-3"), (3, "I", "1"), (4, "D", "5"),
    ]
    assert [(c["metadata"]["source_doc_name"], c["document"]) for c in metadata["used_chunks"]] == [
        ("Manual B", "Display diagram"), ("Manual B", "Table: Speed\nSpeed\n70"),
    ]
    assert result["answer"] == "Display [chunk:2]. Speed [chunk:3]. Display [chunk:2]."
    stats = metadata["threeway_citation_stats"]
    assert (stats["valid_tags_before"], stats["invalid_tags_before"], stats["unique_after"]) == (3, 1, 2)
    assert stats["format"] == "nonstandard"

    # The test bundle has no PDF files to verify the cited page hints against.
    for chunk in metadata["used_chunks"]:
        meta = chunk["metadata"]
        meta.update(indexed_page_range=meta["page_range"], page_verified=False)

    machine = {"document": {"controller": [{"filename": "Manual B.PdF", "description": "Controller guide"}]}}
    load = Mock(return_value={"M005": machine, "M003": {}})
    monkeypatch.setattr(threeway_v2, "load_machine_info", load)
    monkeypatch.setattr(threeway_v2, "registered_bundle", Mock(return_value="bundle"))
    pool = Mock()

    @asynccontextmanager
    async def admission(bundle):
        yield False, asyncio.sleep(0, result=object())

    pool.admission = admission
    monkeypatch.setattr(threeway_v2, "worker_pool", lambda: pool)
    monkeypatch.setattr(threeway_v2, "send_request", Mock())
    monkeypatch.setattr(threeway_v2, "read_event", AsyncMock(side_effect=[*events, {"type": "result", "data": result}]))
    scope = {"factory_id": "yunam", "machine_code": "M005"}
    descriptions = {"Manual B": "Controller guide"}
    if streaming:
        assert {"type": "replace", "data": ""} in events
        save = Mock()
        monkeypatch.setattr(answer_jobs.database, "updateChatMessage", save)
        job = answer_jobs.AnswerJob(1, 2, "3wayVer2", "operator")
        stream_events = threeway_v2.stream_threeway_v2("Settings?", **scope)
        asyncio.run(job.run(stream_events))
        _, saved_answer, saved_metadata = save.call_args.args
        assert job.status == "completed"
        assert job.snapshot()["content"] == saved_answer == result["answer"]
        assert job.snapshot()["metadata"]["used_chunks"] == metadata["used_chunks"]
        assert json.loads(saved_metadata)["used_chunks"] == metadata["used_chunks"]
        assert json.loads(saved_metadata)["threeway_citation_stats"] == metadata["threeway_citation_stats"]
        assert json.loads(saved_metadata)["controller_descriptions"] == descriptions
    else:
        answer = asyncio.run(threeway_v2.answer_threeway_v2("Settings?", **scope))
        assert answer == {"answer": result["answer"], "metadata": {**metadata, "controller_descriptions": descriptions}}
    load.assert_called_once_with(factory_id="yunam")


def test_worker_reports_recovered_and_unresolved_groups(chat):
    chat.side_effect = ["Draft", "Draft", "설정합니다 [2][3]. 확인합니다 [4][99].\n점검 → [2]"]
    result = worker.answer(None, "Settings?")
    assert result["answer"] == "설정합니다 [chunk:2][chunk:3]. 확인합니다 [4][99].\n점검 → [chunk:2]"
    metadata = threeway_v2.answer_metadata(result)
    assert [item["index"] for item in metadata["used_chunks"]] == [2, 3]
    assert metadata["threeway_citation_stats"] == {
        "candidates": 4, "valid_tags_before": 0, "invalid_tags_before": 0,
        "numeric_groups": 3, "numeric_markers": 5,
        "recovered_before_period": 1, "recovered_at_line_end": 1,
        "unique_after": 2, "format": "nonstandard",
    }


def test_uncited_answer_keeps_only_reference_cards(chat):
    chat.return_value = "The manual does not say."
    metadata = threeway_v2.answer_metadata(worker.answer(None, "Settings?"))
    assert len(metadata["chunks"]) == 4
    assert metadata["used_chunks"] == []
    assert metadata["threeway_citation_stats"]["format"] == "none"


def test_existing_answers_receive_only_matching_machine_controller_descriptions(monkeypatch):
    def evidence(*names):
        return [{"metadata": {"source_doc_name": name}} for name in names]

    def row(idx, mode, metadata):
        return (idx, 41, "assistant", "Old answer", "", None, None, mode, json.dumps(metadata), None, None)

    controller = [
        {"filename": "Part 1.PDF", "description": " Control settings "},
        {"filename": "Part 11.pdf", "description": "Another volume"},
        {"filename": "Part.02.pdf", "description": "Alarms"},
        {"filename": "Conflict.pdf", "description": "First"},
        {"filename": "CONFLICT.PDF", "description": "Second"},
        "Legacy.pdf", {"filename": "NoDescription.pdf"}, {"filename": "Empty.pdf", "description": " "},
    ]
    machine = {"document": {"controller": controller, "manual": [{"filename": "Manual.pdf", "description": "Manual"}]}}
    machines = {"M003": machine, "M005": {"document": {"controller": [{"filename": "Foreign.pdf", "description": "Other"}]}}}
    rows = [
        row(1, "3wayVer2", {"chunks": evidence("part 1", "Conflict", "Part 1 extra", "Legacy", "NoDescription", "Empty", "Manual", "Foreign")}),
        row(2, "3wayVer2", {"used_chunks": evidence("PART.02.PDF")}),
        row(3, "rag", {"chunks": evidence("part 1")}),
        row(4, "3wayVer2", {"document_open_request": True, "chunks": evidence("part 1")}),
    ]
    request = object()
    load = Mock(return_value=machines)
    monkeypatch.setattr(historyRouter, "request_factory", lambda req: "yunam")
    monkeypatch.setattr(historyRouter, "load_machine_info", load)
    monkeypatch.setattr(historyRouter.database, "getChatSessionInfo", lambda session_id: {"machine_code": "M003", "factory": "yunam"})
    monkeypatch.setattr(historyRouter.database, "getChatMessagesBySession", lambda session_id: rows)
    messages = historyRouter.getMessages(historyRouter.GetMessagesRequest(session_id=41), request)
    assert [m["metadata"].get("controller_descriptions") for m in messages] == [
        {"part 1": "Control settings"}, {"PART.02.PDF": "Alarms"}, None, None,
    ]
    load.assert_called_once_with(request)
    saved = asyncio.run(historyRouter.watch_answer(41, 2, request))
    assert saved["metadata"]["controller_descriptions"] == {"PART.02.PDF": "Alarms"}
