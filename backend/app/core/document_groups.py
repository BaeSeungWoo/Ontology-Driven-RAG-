import re


DOCUMENT_GROUP_NAMES = {
    "manual": "장비 관련 매뉴얼",
    "controller": "컨트롤러 관련 매뉴얼",
    "electrical": "전기도면/회로도",
    "etc": "기타",
}
DOCUMENT_GROUP_KEYWORDS = {
    **{label: kind for kind, label in DOCUMENT_GROUP_NAMES.items()},
    "매뉴얼": "manual", "메뉴얼": "manual", "설명서": "manual", "manual": "manual",
    "장비": "manual", "장비 매뉴얼": "manual", "장비 설명서": "manual",
    "도면": "electrical", "전기도면": "electrical", "전기 도면": "electrical",
    "회로도": "electrical", "배선도": "electrical", "electrical": "electrical",
    "컨트롤러": "controller", "컨트롤러 매뉴얼": "controller", "컨트롤러 메뉴얼": "controller",
    "컨트롤러 설명서": "controller", "컨트롤러 문서": "controller", "controller": "controller",
    "기타 문서": "etc", "etc": "etc",
}

# Generic nouns can be part of a purpose or machine reference, e.g. "파라미터 매뉴얼".
_GROUP_ALIASES = DOCUMENT_GROUP_KEYWORDS.keys() - {"매뉴얼", "메뉴얼", "설명서", "manual", "장비"}
_ALIASES_PATTERN = "|".join(re.escape(alias) for alias in sorted(_GROUP_ALIASES, key=lambda alias: (-len(alias), alias)))
_EXPLICIT_SCOPE = re.compile(rf"(?<![\w/])({_ALIASES_PATTERN})\s*(?:[을를]\s*)?(?:기준(?:으로)?|(?:(?:안|중)\s*)?에서)(?!\w)")


def requested_document_group(question: str) -> str | None:
    match = _EXPLICIT_SCOPE.search(" ".join(question.casefold().split()))
    return DOCUMENT_GROUP_KEYWORDS[match[1]] if match else None
