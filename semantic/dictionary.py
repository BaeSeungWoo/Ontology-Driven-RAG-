"""시맨틱 사전 로딩과 검증. 서비스 설정과 DB를 읽지 않는다."""

import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

RESOURCES = Path(__file__).resolve().parent.parent / "semantic_resources"
CORE = RESOURCES / "common/core.json"
PILOT = RESOURCES / "yunam/dhf8000/pilot.json"
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Key = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$")]


def normalize(text: str) -> str:
    """원문과 별도로 비교용 사본을 만든다. 기호와 선행 0은 유지한다."""
    return " ".join(unicodedata.normalize("NFKC", text).upper().split())


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Term(Record):
    id: Key
    kind: Literal["component", "operation", "attribute"]
    names: tuple[Name, ...] = Field(min_length=1)
    source: Name | None = None


class Hint(Record):
    when_all: tuple[Key, ...] = Field(min_length=1)
    prefer: tuple[Key, ...] = Field(min_length=1)


class Dictionary(Record):
    version: Name
    status: Literal["draft", "approved"]
    approved_by: Name | None = None
    factory: Name
    model: Name
    machines: tuple[Name, ...] = Field(min_length=1)
    terms: tuple[Term, ...] = Field(min_length=1)
    hints: tuple[Hint, ...] = ()

    @model_validator(mode="after")
    def check_consistency(self) -> "Dictionary":
        if self.status == "approved" and not self.approved_by:
            raise ValueError("승인 사전에는 승인자가 필요합니다.")
        ids = set()
        owners = {}
        for term in self.terms:
            if term.id in ids:
                raise ValueError(f"중복 개념 ID {term.id}")
            ids.add(term.id)
            for name in term.names:
                # 한글 단어 사이의 공백만 선택 사항이다. 같은 개념의 표기 차이는 허용한다.
                key = re.sub(r"(?<=[가-힣]) (?=[가-힣])", "", normalize(name))
                if owners.setdefault(key, term.id) != term.id:
                    raise ValueError(f"다른 개념과 별칭 충돌 {name}")
        for hint in self.hints:
            if not ids.issuperset(hint.when_all):
                raise ValueError(f"등록되지 않은 개념을 참조하는 힌트 {hint.when_all}")
        return self


class AdditionalNames(Record):
    id: Key
    names: tuple[Name, ...] = Field(min_length=1)
    source: Name


class PilotDictionary(Dictionary):
    aliases: tuple[AdditionalNames, ...] = ()


@lru_cache(maxsize=2)
def load_dictionary(profile: str = "core") -> Dictionary:
    """기본 사전을 고정하고, 명시적으로 선택한 경우에만 실험 사전을 병합한다."""
    if profile not in ("core", "pilot"):
        raise ValueError("profile은 core 또는 pilot이어야 합니다.")
    base = Dictionary.model_validate_json(CORE.read_bytes())
    if profile == "core":
        return base

    extra = PilotDictionary.model_validate_json(PILOT.read_bytes())
    for field in ("factory", "model", "machines"):
        if getattr(base, field) != getattr(extra, field):
            raise ValueError(f"확장 사전의 적용 범위가 다릅니다 ({field}).")
    if any(not term.source for term in extra.terms):
        raise ValueError("추가 용어에 질문 또는 매뉴얼 출처가 필요합니다.")
    terms = {term.id: term for term in base.terms}
    for entry in extra.aliases:
        if entry.id not in terms:
            raise ValueError(f"별칭을 추가할 기본 개념이 없습니다 ({entry.id}).")
        term = terms[entry.id]
        terms[entry.id] = term.model_copy(update={"names": term.names + entry.names})
    # 실험 결과를 운영 승인으로 해석하지 않도록 항상 초안으로 표시한다.
    return Dictionary(
        version=f"{base.version}+{extra.version}", status="draft",
        factory=base.factory, model=base.model, machines=base.machines,
        terms=tuple(terms.values()) + extra.terms, hints=base.hints + extra.hints,
    )
