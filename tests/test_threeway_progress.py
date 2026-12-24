import asyncio
from contextlib import asynccontextmanager
import json
from unittest.mock import AsyncMock, Mock

import pytest

from app import main
from app.core import answer_jobs, threeway_v2


@pytest.mark.parametrize("outcome, stages", [
    ("blocked", ["queue", "question_analysis"]),
    ("document", ["queue", "question_analysis", "document_request"]),
    ("answer", ["queue", "question_analysis", "document_request", "worker_queue", "draft"]),
])
def test_threeway_progress_follows_actual_work(monkeypatch, outcome, stages):
    monkeypatch.setenv("FACTORY_IDS", "yunam")
    service = Mock()
    service.config.id = "yunam"
    service.ask_stream = lambda **kw: threeway_v2.stream_threeway_v2(
        kw["question"], factory_id="yunam", machine_code=kw["effective_machine_code"])
    monkeypatch.setattr(main, "get_service", Mock(return_value=service))
    monkeypatch.setattr(main, "require_machine_ready", Mock())
    monkeypatch.setattr(main.database, "getChatSessionInfo", Mock(return_value={"factory": "yunam", "machine_code": "M005"}))
    monkeypatch.setattr(main.database, "createAnswerTurn", Mock(return_value=(1, 2)))
    save = Mock()
    monkeypatch.setattr(main.database, "updateChatMessage", save)

    async def analyze(*args):
        assert answer_jobs.active[1].metadata["progress_history"][-1]["stage"] == "question_analysis"
        assert answer_jobs.active[1].metadata["progress_message"] == "장비/매뉴얼 확인 중"
        return {"decision": "BLOCK" if outcome == "blocked" else "PASS", "reason": "다른 장비입니다."}

    async def document(*args):
        assert answer_jobs.active[1].metadata["progress_history"][-1]["stage"] == "document_request"
        return ({}, "문서를 엽니다.") if outcome == "document" else None

    monkeypatch.setattr(main, "check_question_scope", analyze)
    monkeypatch.setattr(main, "document_reply", document)

    @asynccontextmanager
    async def admission(bundle):
        assert answer_jobs.active[1].metadata["progress_history"][-1]["stage"] == "worker_queue"
        yield False, asyncio.sleep(0, result=object())

    monkeypatch.setattr(threeway_v2, "load_machine_info", Mock(return_value={}))
    monkeypatch.setattr(threeway_v2, "registered_bundle", Mock(return_value="bundle"))
    monkeypatch.setattr(threeway_v2, "worker_pool", Mock(return_value=Mock(admission=admission)))
    monkeypatch.setattr(threeway_v2, "send_request", Mock())
    monkeypatch.setattr(threeway_v2, "read_event", AsyncMock(side_effect=[
        {"type": "progress", "data": {"stage": "draft", "message": "초안을 작성하는 중"}},
        {"type": "result", "data": {"items": [], "answer": "답변", "retrieved": {}, "source_order": []}},
    ]))

    async def run():
        request = main.ChatRequest(session_id="1", question="질문", mode="3wayVer2", background=True)
        started = await main.chat_endpoint("vllm_config", request, None)
        job = answer_jobs.active[1]
        initial = list(started["metadata"].get("progress_history", []))
        await job.task
        assert [step["stage"] for step in initial] == ["queue"]
        assert initial[0]["elapsed_ms"] == 0
        assert job.status == "completed"
        history = json.loads(save.call_args.args[2])["progress_history"]
        assert [step["stage"] for step in history] == stages
        times = [step["elapsed_ms"] for step in history]
        assert times == sorted(times) and times[-1] <= job.metadata["elapsed_ms"]

    asyncio.run(run())
