"""Extract the requested targets once, then check them against the selected machine."""
import json
import logging
import re
from typing import Literal

from pydantic import BaseModel, StrictBool

from app.core.document_action import catalog_for, model_json
from app.core.llm_handler import OpenAILLM
from app.core.threeway_v2 import controller_description_catalog


class Mention(BaseModel):
    text: str
    kind: Literal["machine", "controller", "document"]
    role: Literal["target", "comparison", "background", "excluded"]


class Extraction(BaseModel):
    mentions: list[Mention]
    uncertain: StrictBool


CONTROLLER = re.compile(r"(?<![a-z0-9])\d{1,3}(?:i[ -]?[a-z]{1,3}\d?|MB)(?![a-z0-9])", re.I)
# The same revision is written as /05 in descriptions and _05 or @05 in filenames.
DOCUMENT = re.compile(r"(?<![a-z0-9])b[- ]?(\d{4,})([a-z]{0,3})(-\d+)?(?:[/_@](\d+))?(?![a-z0-9])")


def _key(text):
    return re.sub(r"[\s.#_\-/()]", "", text.casefold())


def _identifiers(code, info):
    return (code, info["machine_name"], *info.get("machine_aliases", []))


def _controller_names(info):
    version = info.get("machine_ver") or ""
    # Some factories include the PMC or memory option alongside the model.
    base = version.partition("(")[0].removesuffix(" PMC")
    maker = info.get("machine_controller") or ""
    return {_key(version), _key(base), _key(maker + version)}


def _document_mismatch(text, current, machines):
    files = catalog_for(current)
    if number := DOCUMENT.fullmatch(text):
        series, language, volume, revision = number.groups()
        sources = [*files, *controller_description_catalog(current).values()]
        return not any(
            series == match[1] and (not language or language == match[2])
            and volume == match[3] and (not revision or revision == match[4])
            for source in sources for match in DOCUMENT.finditer(source.casefold())
        )

    title = _key(text.removesuffix(".pdf"))
    if title in {_key(name.casefold().removesuffix(".pdf")) for name in files}:
        return False
    # A category such as "파라미터 매뉴얼" is not an identifiable document.
    return text.endswith(".pdf") or any(
        title == _key(name.casefold().removesuffix(".pdf"))
        for info in machines.values() for name in catalog_for(info))


def _mismatch(mention, machines, code):
    current = machines[code]
    name = current["machine_name"]
    text = mention.text.strip()
    if mention.kind == "document":
        if _document_mismatch(text.casefold(), current, machines):
            return f"현재 선택한 {name}에 요청하신 문서({text})가 등록되어 있지 않습니다."
        return

    key = _key(text)
    matched = {c for c, info in machines.items() if key in map(_key, _identifiers(c, info))}
    if matched:
        if code not in matched:
            return f"현재 선택한 장비는 {name}입니다. 요청하신 {text} 장비를 선택한 뒤 다시 질문해 주세요."
        return

    model = re.sub(r"^(?:fanuc|화낙|파낙|화나크)", "", key)
    selected = current.get("machine_ver") or ""
    if not model or not selected or model in _controller_names(current):
        return
    if CONTROLLER.fullmatch(model) or (mention.kind == "controller" and any(
            model in _controller_names(info) for info in machines.values())):
        return f"현재 선택한 {name}의 컨트롤러는 {selected}입니다. 요청하신 {text}와 일치하지 않습니다."


def default_scope_prompt(registry_path):
    with registry_path.open(encoding="utf-8") as registry:
        return "\n".join(json.load(registry)["question_scope"]["instructions"])


async def check_question_scope(service, question, machine_code, prompt=None):
    machines = service.config.machines
    current = machines[machine_code]
    controller = " ".join(filter(None, (current.get("machine_controller"), current.get("machine_ver"))))
    # M codes can also be CNC commands, including when two commands are compared.
    targets = re.sub(r"(?i)\bM\d+(?=\s*(?:지령|명령))", " ", question)
    folded = targets.casefold()
    data = {
        "selected": {"machine": current["machine_name"], "controller": controller},
        "names_by_type": {
            "machine": [s for code, info in machines.items() for s in _identifiers(code, info)
                        if s and s.casefold() in folded],
            "controller": CONTROLLER.findall(question),
        },
        "question": question,
    }
    passed = {"decision": "PASS", "reason": ""}
    try:
        if prompt is None:
            prompt = default_scope_prompt(service.prompt_manager.registry_path)
        options = {"retry": False} if isinstance(service.llm, OpenAILLM) else {}
        result = Extraction.model_validate(await model_json(service.llm, prompt, data, **options))
    except Exception as exc:
        logging.warning("질문 대상 추출 실패로 기존 답변 절차를 계속합니다 (%s).", type(exc).__name__)
        return passed
    if result.uncertain:
        return passed

    # Shared PDF filenames may contain other machine names. Only count separate requests.
    outside_titles = folded
    for filename in catalog_for(current):
        outside_titles = outside_titles.replace(filename.casefold(), " ")
    for mention in result.mentions:
        if mention.role not in ("target", "comparison") or not mention.text.strip() or mention.text not in question:
            continue
        if mention.kind != "document" and mention.text.casefold() not in outside_titles:
            continue
        if reason := _mismatch(mention, machines, machine_code):
            return {"decision": "BLOCK", "reason": reason}
    return passed
