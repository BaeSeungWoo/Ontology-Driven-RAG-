import re
from contextlib import aclosing

from app.factories.config import CONFIGS


RETRY_NOTICE = "답변을 다시 생성하고 있습니다."
RETRY_RULE = (
    "\n\n동일한 항목과 설명을 반복하지 마세요. 각 파라미터는 한 번만 설명하고, "
    "근거에서 확인되는 항목을 모두 설명했다면 답변을 마무리하세요. "
    "파라미터 기호와 번호·비트의 조합은 근거에 함께 명시된 표기만 그대로 옮기세요. "
    "인접한 표의 번호를 추정하거나 개별 주의사항을 전체에 일반화하지 마세요."
)


class RepeatedAnswerError(RuntimeError):
    pass


class RepetitionDetector:
    def __init__(self):
        self.pending = ""
        self.recent = []

    def feed(self, token: str) -> bool:
        # Keep unfinished sentences across token boundaries, including decimal numbers.
        parts = re.split(r"\n|(?<=다\.)|(?<=[!?。])|(?<=\.)\s+", self.pending + token)
        self.pending = parts.pop()
        for line in parts:
            line = line.strip()
            if not line:
                continue
            text = re.sub(r"^[-+*•]\s+|^\d+[.)]\s+", "", line)
            text = re.sub(r"[\s*`]", "", text)
            if "|" in line or len(text) < 10:
                self.recent.clear()
                continue
            self.recent.append(text)
            self.recent = self.recent[-9:]
            for size in (1, 2, 3):
                if len(self.recent) >= size * 3 and self.recent[-3 * size:] == self.recent[-size:] * 3:
                    return True
        return False


async def rag_tokens(llm, messages, config):
    penalties = (None, 1.05, 1.10) if config == CONFIGS["vllm_config"].llm else (None, None)
    for retry, penalty in enumerate(penalties):
        detector = RepetitionDetector()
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
