import re


RETRY_RULE = (
    "\n\n동일한 항목과 설명을 반복하지 마세요. 각 파라미터는 한 번만 설명하고, "
    "근거에서 확인되는 항목을 모두 설명했다면 답변을 마무리하세요. "
    "파라미터 기호와 번호·비트의 조합은 근거에 함께 명시된 표기만 그대로 옮기세요. "
    "인접한 표의 번호를 추정하거나 개별 주의사항을 전체에 일반화하지 마세요."
)


_BIT = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,31}\(No\.\d+#(\d{1,6})\)", re.I)
_CITATION = re.compile(r"\[chunk:\d+\]", re.I)
_PARAMETER_PREFIX = re.compile(
    r"^(Parameter(?:No\.\d+|[A-Za-z0-9_]+\(No\.\d+(?:#\d+)?\)))(?:[:：]|[은는이가])", re.I
)
_MAX_CYCLE = 12


def _compact(text):
    return re.sub(r"[\s*`]", "", _CITATION.sub("", text))


class RepetitionDetector:
    def __init__(self, evidence="", *, check_relists=False):
        self.pending = ""
        self.recent = []
        self.evidence = _compact(evidence)
        self.bits = []
        self.predecessors = {} if check_relists else None
        self.previous = None

    def _relisted(self, text):
        if "|" in text:
            self.previous = None
            return False
        text = re.sub(r"^주의(?:사항)?[:：]", "", text)
        if len(text) < 18 or text.startswith("#") or text.endswith((":", "：")):
            return False
        text = _PARAMETER_PREFIX.sub(r"\1:", text)
        previous, self.previous = self.previous, text
        # Allow one reminder. Stop at the third occurrence or the same pair of explanations twice.
        before = self.predecessors.setdefault(text, [])
        if len(before) >= 2 or (previous and previous != text and previous in before):
            return True
        before.append(previous)
        return False

    def _increasing_bits(self, text):
        match = _BIT.search(text)
        if not match:
            self.bits.clear()
            return False
        key = text[:match.start(1)] + text[match.end(1):]
        number = int(match[1])
        if self.bits and self.bits[-1][:2] != (key, number - 1):
            self.bits.clear()
        # A documented run of distinct bit settings is not a generation loop.
        self.bits.append((key, number, match[0].removeprefix("Parameter") in self.evidence))
        self.bits = self.bits[-3:]
        return len(self.bits) == 3 and not all(item[2] for item in self.bits)

    def feed(self, token: str) -> bool:
        # Compare a table row as one item even when a cell contains sentences.
        rows = (self.pending + token).split("\n")
        parts = []
        for row in rows:
            if "|" in row:
                parts.append(row)
            else:
                parts.extend(re.split(r"(?<=다\.)|(?<=[!?。])|(?<!No\.)(?<=\.)\s+", row))
        self.pending = parts.pop()
        for line in parts:
            line = line.strip()
            if not line:
                continue
            text = re.sub(r"^[-+*•]\s+|^\d+[.)]\s+", "", line)
            text = _compact(text)
            if not text.strip(",.|"):
                continue
            if self.predecessors is not None and self._relisted(text):
                return True
            if re.fullmatch(r"[|:-]+", text) or (len(text) < 10 and "|" not in text):
                self.recent.clear()
                self.bits.clear()
                continue
            if self._increasing_bits(text):
                return True
            self.recent.append(text)
            self.recent = self.recent[-2 * _MAX_CYCLE:]
            for size in range(1, min(_MAX_CYCLE, len(self.recent) // 2) + 1):
                # Short phrases can legitimately occur twice. Stop longer loops on the second pass.
                repeats = 3 if size <= 3 else 2
                if self.recent[-size * repeats:] == self.recent[-size:] * repeats:
                    return True
        return False
