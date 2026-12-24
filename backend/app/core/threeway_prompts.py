"""Editable stages of the 3way Ver2 question flow."""
from pathlib import Path

from app.core import document_action
from app.core.answer_format import ANSWER_FORMAT
from app.core.question_scope import default_scope_prompt


def default_threeway_rules() -> dict[str, str]:
    from services.threeway_v2.src.graphrag3way import generate

    registry = Path(__file__).resolve().parents[2] / "prompts" / "registry.json"
    return {
        "scope": default_scope_prompt(registry),
        "document": document_action.PROMPT,
        "pages": document_action.PAGE_PROMPT,
        "rewrite": generate.SYSTEM_REWRITE,
        "draft1": generate.SYSTEM_FUSION_V3,
        "draft2": generate.SYSTEM_SINGLE,
        "synth": generate.SYSTEM_SYNTH_V3,
        "answer_format": generate.ANSWER_FORMAT_V3 + ANSWER_FORMAT,
    }


def validate_threeway_rules(rules) -> dict[str, str]:
    if not isinstance(rules, dict) or rules.keys() != default_threeway_rules().keys():
        raise ValueError("3way Ver2 지시문 구성이 다릅니다. 서비스 설정에서 저장본을 확인해 주세요.")
    if not all(isinstance(value, str) and value.strip() for value in rules.values()):
        raise ValueError("3way Ver2의 각 단계에 지시문을 입력해 주세요.")
    return rules
