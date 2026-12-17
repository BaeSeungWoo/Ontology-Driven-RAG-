"""질문의 기호를 통째로 추출하고, 세션 장비와 질문에 적힌 장비를 구별한다."""

import re
from dataclasses import dataclass

from .dictionary import normalize

# 문장 끝의 마침표는 허용하되 X8.4와 X8.40, T21과 T21_A는 구별한다.
LEFT = r"(?<![A-Z0-9_])(?<![A-Z0-9][.-])"
RIGHT = r"(?![A-Z0-9_]|[.-][A-Z0-9])"
CODE = re.compile(
    LEFT + r"(?:[A-Z]+[0-9][A-Z0-9]*(?:[._-][A-Z0-9]+)*"
    r"|[A-Z]+-[0-9][A-Z0-9]*(?:[._-][A-Z0-9]+)*"
    r"|[0-9]{4,}(?:-[A-Z0-9]+)+|[0-9]{4})" + RIGHT
)
MODEL = re.compile(LEFT + r"DHF[ -]?([0-9]+)(?![A-Z0-9_])(?: *# *([0-9]+))?")
MACHINE_NUMBER = re.compile(r"(?<![A-Z0-9_])([0-9]+) *호기")
UNIT = re.compile(r"^ *(?:(?:RPM|R/MIN|MM|CM|KG|MPA|BAR|HZ|V|KW)(?![A-Z])|분|초|시간|회전|년|개|번지|%)")
ALARM = re.compile(r"알 *람|경보|경고|오류|에러|메시지|메세지|ALARM|ERROR|MESSAGE|표시|떠요|떴|나오는데")
COMMAND = re.compile(r"^ *(?:[을를] *)?(?:지령|명령|코드|실행|COMMAND|CODE)")


@dataclass(frozen=True)
class Identifiers:
    codes: tuple[str, ...]
    machines: tuple[str, ...]
    models: tuple[str, ...]
    spans: tuple[tuple[int, int], ...]


def contains_identifier(text: str, identifier: str) -> bool:
    """대소문자·전각 차이를 허용하는 완전 일치 검사. 알람 문맥 판정은 별도로 수행한다."""
    key = normalize(identifier)
    return bool(key and re.search(LEFT + re.escape(key) + RIGHT, normalize(text)))


def extract_identifiers(text: str) -> Identifiers:
    """정규화한 질문에서 명시된 기호만 추출한다. 코드에서 부품명을 추론하지 않는다."""
    models, machines, codes, spans = [], [], [], []
    for match in MODEL.finditer(text):
        models.append("DHF" + match[1])
        spans.append(match.span())
        if match[2]:
            machines.append(_machine_id(match[2]))
    for match in MACHINE_NUMBER.finditer(text):
        machines.append(_machine_id(match[1]))
        spans.append(match.span())

    reserved = tuple(spans)
    for match in CODE.finditer(text):
        if any(start <= match.start() < end for start, end in reserved):
            continue
        value = match[0]
        before, after = text[max(0, match.start() - 12):match.start()], text[match.end():match.end() + 40]
        if value.isdigit():
            # 네 자리 숫자는 알람·메시지 문맥에서만 채택한다. 속도나 치수는 제외한다.
            if UNIT.match(after) or not ALARM.search(before + " " + after):
                continue
        is_equipment = re.search(r"(?:장비|호기|설비) *$", before) or re.match(r"^ *(?:장비|호기|설비)", after)
        is_command = COMMAND.match(after) or re.search(r"(?:지령|명령|M *코드) *$", before)
        # M06·M03·M102 등 일반 M 코드는 보존하고, M0xx 형식의 호기는 보수적으로 확인한다.
        if re.fullmatch(r"M\d{3,}", value) and (is_equipment or (value.startswith("M0") and not is_command)):
            machines.append(value)
        else:
            codes.append(value)
        spans.append(match.span())

    return Identifiers(
        codes=tuple(dict.fromkeys(codes)), machines=tuple(dict.fromkeys(machines)),
        models=tuple(dict.fromkeys(models)), spans=tuple(sorted(spans)),
    )


def _machine_id(number: str) -> str:
    """동일 기종의 1·2호기를 분리한다. 다른 번호는 미확인 상태로 둔다."""
    return {"1": "M005", "2": "M051"}.get(number, "#" + number)
