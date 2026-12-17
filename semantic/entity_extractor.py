"""시맨틱 사전으로 대상을 식별하고, 질문에 나타난 속성과 보조 검색어를 분리한다."""

import re
from functools import lru_cache

from .dictionary import Dictionary, Term, load_dictionary, normalize
from .identifiers import extract_identifiers

# 한글 형태소를 임의로 잘라내지 않고, 등록된 표현 직후의 조사·어미만 허용한다.
SUFFIX = (
    r"(?:으로부터|에서는|에서도|으로는|으로|에서|까지|부터|마다|이나|하고|한테|"
    r"인가요|인가|인지|이에요|예요|이고|이야|이랑|일까|입니까|있나요|는요|은요|에요|가요|도요|"
    r"하다가|하려면|해요|해야|하세요|하는|해|할|시|고|"
    r"은|는|이|가|을|를|의|와|과|도|로|에|만|용|랑|나|요)"
)
END = rf"(?=(?:{SUFFIX})?(?![A-Z0-9_가-힣]))"
_TRAILING = re.compile(SUFFIX + r"(?![가-힣A-Z0-9_])")
ENGLISH = re.compile(r"[A-Z]+(?:[ -][A-Z]+)*")
MAX_TOKENS = 12


@lru_cache(maxsize=2)
def _patterns(dictionary: Dictionary) -> tuple[tuple[Term, re.Pattern], ...]:
    """단어 사이 공백은 한글에서만 생략할 수 있게 한다."""
    patterns = []
    for term in dictionary.terms:
        forms = set()
        for name in term.names:
            phrase = normalize(name)
            # 임의의 글자 사이를 띄지 않고, 사전에 제시된 단어 경계만 선택적으로 둔다.
            pattern = re.sub(r"(?<=[가-힣])\\ (?=[가-힣])", " ?", re.escape(phrase))
            forms.add(pattern)
        for form in sorted(forms):
            patterns.append((term, re.compile(r"(?<![가-힣A-Z0-9_])" + form + END)))
    return tuple(patterns)


def _matches(text: str, dictionary: Dictionary, reserved: tuple) -> list[dict]:
    """식별자는 보호한다. 시작점이 같으면 긴 별칭을 선택해 내부 단어의 중복 검출을 막는다."""
    candidates = []
    for term, pattern in _patterns(dictionary):
        for match in pattern.finditer(text):
            # ‘위치 오류’는 증상을 표현한다. 해당 구간만 제외해 뒤의 실제 위치 질문은 살린다.
            if term.id == "location" and re.match(r" *(?:오류|에러|이상|ERROR)", text[match.end():]):
                continue
            if not any(left < match.end() and match.start() < right for left, right in reserved):
                candidates.append((match.start(), -match.end(), term.id, term))

    matches = []
    cursor = 0
    for start, neg_end, _, term in sorted(candidates, key=lambda item: item[:3]):
        if start < cursor:
            continue
        cursor = -neg_end
        matches.append({
            "id": term.id, "kind": term.kind, "name": term.names[0],
            "alias": text[start:cursor], "span": [start, cursor],
        })
    return matches


def _expansion(text: str, matches: list[dict], dictionary: Dictionary) -> list[str]:
    """한 개념당 영문 대표 별칭 하나만 사용한다. 원문에 이미 있는 영단어는 제외한다."""
    seen = set(re.findall(r"[A-Z0-9_]+", text))
    terms = {term.id: term for term in dictionary.terms}
    tokens = []
    for item in matches:
        if ENGLISH.fullmatch(item["alias"]):
            continue
        name = next((name for name in terms[item["id"]].names if ENGLISH.fullmatch(name)), "")
        for word in re.findall(r"[A-Z]+", name):
            if word not in seen:
                tokens.append(word)
                seen.add(word)
                if len(tokens) == MAX_TOKENS:
                    return tokens
    return tokens


def _residual(text: str, spans: list) -> list[str]:
    """미분석 어절은 검토 후보로만 남긴다. 사전으로 자동 등록하지 않는다."""
    chars = list(text)
    for start, end in spans:
        suffix = _TRAILING.match(text, end)
        if suffix:
            end = suffix.end()
        chars[start:end] = " " * (end - start)
    return list(dict.fromkeys(re.findall(r"[가-힣A-Z0-9]+(?:[.-][가-힣A-Z0-9]+)*", "".join(chars))))


def analyze(question: str, *, profile: str = "core", factory: str = "yunam",
            machine: str = "M005", role: str = "operator", mode: str = "3wayVer2") -> dict:
    """질문 하나를 독립적으로 분석한다. 검색·답변 생성·로그 저장을 수행하지 않는다."""
    if not isinstance(question, str) or not (text := normalize(question)):
        raise ValueError("공백이 아닌 질문을 입력하세요.")
    dictionary = load_dictionary(profile)
    result = {
        "question": question, "normalized": text,
        "scope": {"factory": factory, "machine": machine, "role": role, "mode": mode},
        "profile": profile, "dictionary_version": dictionary.version,
        "dictionary_status": dictionary.status,
        "status": "out_of_scope", "reason": None,
        "targets": [], "attributes": [], "identifiers": [], "matches": [],
        "mentioned_machines": [], "mentioned_models": [],
        "expansion_tokens": [], "unmatched_words": [],
    }
    if (factory != dictionary.factory or machine not in dictionary.machines
            or role != "operator" or mode != "3wayVer2"):
        result["reason"] = "이 사전의 적용 범위는 yunam M005 operator 3wayVer2입니다."
        return result

    refs = extract_identifiers(text)
    result["mentioned_machines"] = list(refs.machines)
    result["mentioned_models"] = list(refs.models)
    if set(refs.machines) - {machine} or set(refs.models) - {dictionary.model}:
        result.update(status="needs_clarification", reason="질문에 적힌 장비와 선택한 장비가 다릅니다. 호기를 확인해 주세요.")
        return result

    matches = _matches(text, dictionary, refs.spans)
    result["matches"] = matches
    result["identifiers"] = list(refs.codes)
    for match in matches:
        group = "attributes" if match["kind"] == "attribute" else "targets"
        if match["id"] not in result[group]:
            result[group].append(match["id"])
    result["unmatched_words"] = _residual(text, [*refs.spans, *(m["span"] for m in matches)])

    if not result["targets"] and not refs.codes:
        if text.isdigit():
            result.update(status="needs_clarification", reason="이 숫자가 알람 번호인지 확인해 주세요.")
        elif result["attributes"]:
            result.update(status="needs_clarification", reason="어떤 부품이나 동작에 대한 질문인지 알려주세요.")
        else:
            result.update(status="unmatched", reason="대상이나 식별자를 찾지 못했습니다.")
        return result

    result["status"] = "analyzed"
    result["expansion_tokens"] = _expansion(text, matches, dictionary)
    return result
