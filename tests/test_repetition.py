import asyncio
from types import SimpleNamespace

import pytest

from app.core.rag_repetition import RETRY_NOTICE, RepeatedAnswerError, RepetitionDetector, rag_tokens
from app.factories.config import CONFIGS


def bit(n):
    return f"- **Parameter RMI(No.1006#{n})**: 회전축의 감속 Dog 알림을 비활성화합니다."


@pytest.mark.parametrize("text", [
    "\n".join(bit(i) for i in range(11, 14)),
    "\n".join(f"{bit(6)} [chunk:{i}]" for i in range(1, 4)),
    ("| RRFx | 회전축 설정 조건 |\n" * 3).strip(),
    ("| RRFx | 회전축 설정 조건입니다. | 1 |\n" * 3).strip(),
    "원점 복귀 방향을 설정합니다." * 3,
    ("원점 복귀 방향을 설정합니다.\n원점 복귀 속도를 설정합니다.\n" * 3).strip(),
    ("첫 번째 설명이 충분히 깁니다.\n두 번째 설명이 충분히 깁니다.\n세 번째 설명이 충분히 깁니다.\n" * 3).strip(),
])
@pytest.mark.parametrize("split", [False, True])
def test_repetition_across_chunks(text, split):
    detector = RepetitionDetector()
    assert any(detector.feed(token) for token in (text if split else [text])) or detector.feed("\n")


def test_normal_lists():
    evidence = "\n".join(bit(i) for i in range(5))
    detector = RepetitionDetector(evidence)
    assert not detector.feed(evidence + "\n")
    for token in "".join(f"| 원점 복귀 속도를 설정합니다. | No.{i} |\n" for i in range(5)):
        assert not detector.feed(token)
    assert not detector.feed("\n".join(f"| No.{i} | 속도 {i}.5 mm |" for i in range(30)) + "\n")
    assert not detector.feed((bit(6) + "\n") * 2)
    assert not detector.feed("\n".join(f"No.1006#6은 설정값 {i}에서 유효합니다." for i in range(8)) + "\n")


def test_normal_rag_keeps_tokens_and_documented_bits():
    tokens = [bit(i) + f" [chunk:{i}]\n" for i in range(1, 6)]
    messages = [{"role": "system", "content": "rules"},
                {"role": "user", "content": "[참고 정보]\n" + "".join(tokens) + "\n\n[질문]\n비트 설명"}]

    async def stream(prompt, **options):
        assert prompt is messages and not options
        for token in tokens:
            yield token

    async def run():
        return [e async for e in rag_tokens(SimpleNamespace(astream=stream), messages, CONFIGS["vllm_config"].llm)]

    assert asyncio.run(run()) == [{"type": "token", "data": token} for token in tokens]


@pytest.mark.parametrize("vllm", [True, False])
def test_existing_rag_retry_limit(vllm):
    calls = []

    async def stream(prompt, **options):
        calls.append(options.get("repetition_penalty"))
        yield "\n".join(bit(i) for i in range(11, 14))

    async def run():
        config = CONFIGS["vllm_config"].llm if vllm else None
        async for _ in rag_tokens(SimpleNamespace(astream=stream), [{"content": "rules"}], config):
            pass

    with pytest.raises(RepeatedAnswerError):
        asyncio.run(run())
    assert calls == ([None, 1.05, 1.10] if vllm else [None, None])


def test_rag_retry_closes_stream_and_keeps_citations():
    calls, closed = [], []

    async def stream(messages, **options):
        calls.append(options)
        try:
            if len(calls) == 1:
                for i in range(3):
                    yield f"{bit(6)} [chunk:{i}]\n"
                pytest.fail("continued reading a repetitive stream")
            yield "정상 답변 [chunk:2]"
        finally:
            closed.append(True)

    async def run():
        messages = [{"role": "system", "content": "rules"}, {"role": "user", "content": "question"}]
        return [event async for event in rag_tokens(SimpleNamespace(astream=stream), messages, CONFIGS["vllm_config"].llm)]

    assert asyncio.run(run())[-2:] == [
        {"type": "replace", "data": RETRY_NOTICE},
        {"type": "replace", "data": "정상 답변 [chunk:2]"},
    ]
    assert calls == [{}, {"repetition_penalty": 1.05}]
    assert len(closed) == 2
