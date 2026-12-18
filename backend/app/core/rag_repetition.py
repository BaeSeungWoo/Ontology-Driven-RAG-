from contextlib import aclosing

from app.factories.config import CONFIGS
from services.threeway_v2.src.graphrag3way.repetition import RETRY_RULE, RepetitionDetector


RETRY_NOTICE = "답변을 다시 생성하고 있습니다."


class RepeatedAnswerError(RuntimeError):
    pass


async def rag_tokens(llm, messages, config):
    penalties = (None, 1.05, 1.10) if config == CONFIGS["vllm_config"].llm else (None, None)
    evidence = messages[-1]["content"].split("\n\n[질문]", 1)[0].split("\n\n[사용자 프롬프트]", 1)[0]
    for retry, penalty in enumerate(penalties):
        detector = RepetitionDetector(evidence)
        options = {"repetition_penalty": penalty} if penalty is not None else {}
        prompt = messages
        if retry:
            yield {"type": "replace", "data": RETRY_NOTICE}
            system = messages[0]
            prompt = [{**system, "content": system["content"] + RETRY_RULE}, *messages[1:]]

        first = True
        async with aclosing(llm.astream(prompt, **options)) as stream:
            async for token in stream:
                if detector.feed(token):
                    break
                yield {"type": "replace" if retry and first else "token", "data": token}
                first = False
            else:
                if first:
                    raise RuntimeError("모델에서 답변을 받지 못했습니다.")
                if not detector.feed("\n"):
                    return
    raise RepeatedAnswerError("답변이 반복되어 생성을 중단했습니다. 질문의 범위를 좁혀 다시 시도해 주세요.")
