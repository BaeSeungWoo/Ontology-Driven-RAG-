from contextlib import nullcontext
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest

from services.threeway_v2.src.graphrag3way import backend, settings
from services.threeway_v2.src.graphrag3way.generate import Generator
from services.threeway_v2.src.graphrag3way.gpu import GPUInferenceError


REPEATED = "원점 복귀 방향을 설정합니다. [chunk:2]\n" * 3


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("last", ["정상 답변 [chunk:1]", REPEATED])
def test_repetition_penalties_and_limit(monkeypatch, streaming, last):
    client = Mock()
    monkeypatch.setattr(backend, "openai_client", lambda: client)
    monkeypatch.setattr(settings, "ANSWER_TOKENS", 0)
    monkeypatch.setattr(settings, "is_openai", lambda: False)
    create = client.chat.completions.create
    create.side_effect = [response(text, "stop", streaming) for text in [REPEATED, REPEATED, last]]
    engine = Generator(None, backend.Chat(), scorer=Mock())
    emit = Mock() if streaming else None
    if last == REPEATED:
        with pytest.raises(GPUInferenceError, match="반복"):
            engine._vmi_answer("system", lambda budget: "question", emit)
    else:
        assert engine._vmi_answer("system", lambda budget: "question", emit) == last
    calls = [call.kwargs for call in create.call_args_list]
    assert [c["extra_body"].get("repetition_penalty") for c in calls] == [None, 1.05, 1.10]
    assert all(not c["extra_body"]["chat_template_kwargs"]["enable_thinking"] for c in calls)
    assert calls[0]["messages"][0] != calls[1]["messages"][0] == calls[2]["messages"][0]
    if streaming:
        assert [c.args for c in emit.call_args_list if c.args[0] == "replace"] == [("replace", "")] * 2


@pytest.mark.parametrize("first_length", [True, False])
def test_length_and_repetition_share_budget(monkeypatch, first_length):
    monkeypatch.setattr(settings, "ANSWER_TOKENS", 0)
    chat = Mock()
    limit = backend.OutputLimit("length")
    chat.side_effect = [limit, REPEATED, REPEATED] if first_length else [REPEATED, limit, REPEATED]
    with pytest.raises(GPUInferenceError, match="반복"):
        Generator(None, chat, scorer=Mock())._vmi_answer("system", str)
    assert chat.call_count == 3
    assert int(chat.call_args.args[1]) == settings.SOURCE_CHARS // 2


def test_cancel_does_not_retry(monkeypatch):
    monkeypatch.setattr(settings, "ANSWER_TOKENS", 0)
    chat = Mock()
    chat.stream.return_value = (t for t in ["first", REPEATED])
    with pytest.raises(BrokenPipeError):
        Generator(None, chat, scorer=Mock())._vmi_answer("system", str, Mock(side_effect=BrokenPipeError))
    chat.stream.assert_called_once()
    assert list(chat.stream.return_value) == []


def response(text, reason, streaming):
    choice = Obj(finish_reason=reason, message=Obj(content=text), delta=Obj(content=text))
    result = Obj(choices=[choice], usage=None)
    return nullcontext(iter([result])) if streaming else result


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("second", ["stop", "length", "abort", "error"])
def test_truncated_answer_retries_once(monkeypatch, streaming, second):
    monkeypatch.setattr(settings, "ANSWER_TOKENS", 3072)
    client = Mock()
    client.base_url = "http://localhost:8100/v1"
    client.post.return_value = {"count": 5691, "max_model_len": 16384}
    monkeypatch.setattr(backend, "openai_client", lambda: client)
    create = client.chat.completions.create
    create.side_effect = [response("partial", "length", streaming), response("complete", second, streaming)]
    engine = Generator(None, backend.Chat(), scorer=Mock())
    events = []
    emit = (lambda kind, data: events.append((kind, data))) if streaming else None

    def run():
        return engine._vmi_answer("system", lambda budget: "x" * budget, emit)

    if second == "stop":
        assert run() == "complete"
    else:
        with pytest.raises(GPUInferenceError):
            run()
    assert create.call_count == 2
    assert all(call.kwargs["max_tokens"] == 3072 for call in create.call_args_list)
    first, retry = [call.kwargs["messages"][1]["content"] for call in create.call_args_list]
    assert len(retry) < len(first)
    if streaming:
        assert ("replace", "") in events


@pytest.mark.parametrize("reason", ["abort", "error", None])
def test_incomplete_stream_is_not_retried_as_length(monkeypatch, reason):
    client = Mock()
    monkeypatch.setattr(backend, "openai_client", lambda: client)
    create = client.chat.completions.create
    create.return_value = response("partial", reason, True)
    engine = Generator(None, backend.Chat(), scorer=Mock())
    with pytest.raises(GPUInferenceError):
        engine._vmi_answer("system", lambda size: "question", Mock())
    create.assert_called_once()


def test_token_budget_counts_note_and_rechecks_shorter_prompt(monkeypatch):
    monkeypatch.setattr(settings, "ANSWER_TOKENS", 3072)
    monkeypatch.setattr(settings, "ANSWER_NOTE", "한국어")
    monkeypatch.setattr(settings, "SOURCE_CHARS", 24000)
    chat = Mock(return_value="done")
    chat.token_count.side_effect = [(14500, 16384), (13000, 16384)]
    engine = Generator(None, chat, scorer=Mock())
    assert engine._vmi_answer("system", lambda size: "근거" * size + "질문 및 초안") == "done"
    assert chat.token_count.call_count == 2
    system, prompt = chat.call_args.args
    assert system == "system\n한국어"
    assert chat.token_count.call_args.args == (system, prompt)
    assert prompt.endswith("질문 및 초안") and len(prompt) < 48000


def test_fixed_input_cannot_consume_answer_space(monkeypatch):
    monkeypatch.setattr(settings, "ANSWER_TOKENS", 3072)
    chat = Mock()
    chat.token_count.return_value = (6000, 8192)
    engine = Generator(None, chat, scorer=Mock())
    with pytest.raises(GPUInferenceError):
        engine._vmi_answer("system", lambda size: "fixed")
    chat.assert_not_called()
