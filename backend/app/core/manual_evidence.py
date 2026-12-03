"""Check a manual answer against the passages it actually cites before display."""
import json
import re

import httpx
from openai import APIError
from pydantic import BaseModel

from app.core.graph_answer import ManualCitation, ManualDraft
from app.core.graph_model import graph_completion
from app.core.manual_query import PARAMETER_TERM


class ManualResponse(BaseModel):
    facts: list[ManualDraft]
    incomplete: bool = False
    clarify: bool = False


class ManualSections(BaseModel):
    evidence: list[int]
    actions: list[int]
    steps: list[int]


class EvidenceReview(BaseModel):
    approved: list[int]
    complete: bool


class ControllerCitation(BaseModel):
    id: int
    citations: list[ManualCitation]


class ParameterEvidenceReview(EvidenceReview):
    controller_citations: list[ControllerCitation]


MISSING = "질문하신 내용을 제공된 문서 근거에서 확인할 수 없습니다."
UNVERIFIED = "답변과 문서 근거의 일치를 검증하지 못했습니다."
PARTIAL = "질문하신 내용 중 나머지는 제공된 문서 근거에서 확인할 수 없습니다."


def _json(text):
    return json.loads(re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text.strip()))


def _on_off_rows_supported(sentence, passage, excerpts):
    # In legacy indexed tables, a second switch may control the rows of a table
    # about the first switch. Preserve the row heading with its selected value.
    cells = re.findall(r"(?m)^(?:passage: )?R\d+\s*\|\s*C0:\s*([^|\n]+)", passage)
    states = [cell.strip() for cell in cells if cell.strip() in {"ON", "OFF"}]
    if not states:
        return True
    first_state = next(i for i, cell in enumerate(cells) if cell.strip() in states)
    heading = "".join(c.strip() for c in cells[:first_state])
    def normalize(s):
        return re.sub(r"\s+", "", s.lower().replace("스위치", "switch"))
    heading = normalize(heading)
    if not heading:
        return False
    return any(
        re.search(re.escape(heading) + r"(?:가|는|를|의상태가|상태가|상태는)?[:=(]?" + state.lower(), normalize(sentence))
        and any(re.search(r"C0:\s*" + state + r"\s*\|", quote) for quote in excerpts)
        for state in states
    )


async def _format_general_manual_answer(config, messages, question, facts, chunks, incomplete):
    request = [
        {"role": "system", "content": (
            "이미 검토된 매뉴얼 문장을 화면에 배치한다. 번호만 분류하고 새 답변을 쓰지 않는다. "
            "evidence에는 근거를 설명하는 문장, actions에는 현재 질문에 대해 명시된 권장 조치 문장의 번호를 넣는다. "
            "단순 기능 설명, 사례, 조건은 조치로 분류하지 않는다. 나머지는 핵심 답변이다. "
            "steps에는 핵심 답변 중 사용자가 요청했고 문장에 순서가 명시된 실제 작업 단계 번호만 넣는다. "
            "독립된 원인과 점검 항목에 순서를 부여하지 않는다. 해당 항목이 없으면 빈 배열을 반환한다."
        )},
        {"role": "user", "content": json.dumps({
            "question": question, "approved": dict(enumerate(fact.sentence for fact in facts)),
        }, ensure_ascii=False)},
    ]
    layout = ManualSections(evidence=[], actions=[], steps=[])
    if len(facts) > 1:
        try:
            raw, _ = await graph_completion(config, request, ManualSections)
            layout = ManualSections.model_validate(_json(raw), strict=True)
        except (ValueError, APIError, httpx.HTTPError):
            pass
    evidence_ids, action_ids, step_ids = map(set, (layout.evidence, layout.actions, layout.steps))
    ambiguous = (evidence_ids & action_ids) | (evidence_ids & step_ids) | (action_ids & step_ids)

    core, evidence, actions = [], [], []
    step = 0
    for i, fact in enumerate(facts):
        if i in ambiguous:
            core.append(fact.sentence)
        elif i in action_ids:
            actions.append(f"- {fact.sentence}")
        elif i in evidence_ids:
            evidence.append(fact.sentence)
        elif i in step_ids:
            step += 1
            core.append(f"{step}. {fact.sentence}")
        else:
            core.append(fact.sentence)
    if not core and evidence:
        core.append(evidence.pop(0))

    if core and "답변 스니펫 표현 규칙" in messages[0]["content"]:
        if step and step == len(core):
            quoted = "\n".join(f"> {line}" if line else ">" for line in "\n\n".join(core).splitlines())
            core = [f"> [!ACTION] 확인 절차\n{quoted}"]
        elif not re.match(r"\d+\. ", core[0]):
            quoted = "\n".join(f"> {line}" if line else ">" for line in core[0].splitlines())
            core[0] = f"> [!SUMMARY] 확인된 내용\n{quoted}"

    sources = dict.fromkeys(c.source for fact in facts for c in fact.citations)
    books = dict.fromkeys(c.get("metadata", {}).get("source_doc_name") for c in chunks if c["index"] in sources)
    sections = [
        "### 핵심 답변", "\n\n".join(core) or "문서에서 확인된 조치를 아래에 정리했습니다.",
        "### 근거", "\n\n".join(evidence) or ", ".join(book for book in books if book) or "아래 인용 문서",
        "### 권장 조치", "\n".join(actions) or "추가 권장 조치는 제공된 문서 근거에서 확인할 수 없습니다.",
    ]
    if incomplete:
        sections.append(PARTIAL)
    sections.append("".join(f"[chunk:{source}]" for source in sources))
    return "\n\n".join(sections)


async def verified_manual_answer(config, messages, chunks, question):
    if not chunks:
        return MISSING
    parameter_question = PARAMETER_TERM.search(question) is not None
    controller_sources = {c["index"] for c in chunks if (c.get("manual_scope") or "").startswith("컨트롤러")}
    machine_sources = {c["index"] for c in chunks if c.get("manual_scope") == "장비"}
    request = (
        "\n[최종 응답 전 근거 검토용 JSON]\n실제 답변에 쓸 사실을 하나씩 작성한다. "
        "질문에 직접 답하거나 답에 반드시 필요한 적용 조건만 포함한다. 원문이 대상·조건·결론과 그 관계를 "
        "명시해야 한다. 검색 순위, 상식, 이전 답변, 질문자의 전제를 근거로 삼지 않는다. "
        "예시는 예시로, 조건은 조건으로 유지한다. '하면'을 '해야 한다'로 바꾸지 않는다. "
        "비교 질문의 각 조건을 따로 답한다. 표의 스위치와 질문의 스위치가 같은지, "
        "수치가 동일한 열인지 확인한다. 다르면 그 조건은 미확인이다. "
        "각 사실마다 원문의 chunk 번호와 해당 줄 앞의 L번호를 citations에 넣는다. 표는 제목·행·열을 함께 선택한다. "
        "R행/C열 형식 표는 해당 데이터 행을 선택하고 답변에 행 제목과 행 상태를 붙여 쓴다. "
        "한국어 문장에 인용 토큰은 넣지 않는다. 작업 절차는 원문의 순서와 전제조건을 유지한다. "
        "두 매뉴얼 사이에서 선택이 꼭 필요하면 facts에 '컨트롤러 매뉴얼: …', '장비 매뉴얼: …' 순서로 "
        "두 설명만 쓰고 clarify=true로 한다. 선택지마다 기능을 구별하는 사실 하나만 적는다. 조작 순서나 다른 화면 설명까지 덧붙이지 않는다. 각 선택지는 대상과 기능을 함께 설명하는 완결된 원문 한 문장을 그대로 옮긴다. 줄바꿈으로 나뉜 문장은 끝까지 인용한다. 이미 선택했거나 둘 다 요청하면 직접 답한다. "
        "비트 정의를 비롯해 필요한 형식은 sentence 안에서 읽기 쉽게 표현한다. "
        "질문 일부라도 근거가 없으면 incomplete=true로 하고 추측을 생략한다. JSON만 출력한다.\n"
        '{"facts":[{"sentence":"한국어로 쓴 한 가지 사실","citations":[{"source":1,'
        '"line":2}]}],"incomplete":false,"clarify":false}'
    )
    if parameter_question and controller_sources and machine_sources:
        request += (
            "\n같은 정의는 컨트롤러 근거로 한 번만 작성한다. 장비 문서에만 있는 적용 조건은 별개의 사실로 작성한다. "
            "컨트롤러에서 뒷받침할 수 없는 항목을 장비 문서로 답할 때는 장비 매뉴얼 기준임을 문장에 표시한다."
        )
    if parameter_question:
        request += (
            "\n본문에서 정의되는 실제 파라미터 번호나 비트와 역할을 답한다. "
            "절 제목·목차·색인·찾아갈 쪽수만으로 답변하거나 절의 (NO. 1), (NO. 2)를 파라미터 번호로 해석하지 않는다. "
            "같은 매뉴얼에 있거나 이름이 비슷하더라도 질문한 기능과 별개인 기능의 파라미터는 제외한다."
        )
    passages = {c["index"]: c["document"] for c in chunks}
    line_map = {i: [line.strip() for line in re.sub(r"</tr>", "</tr>\n", body, flags=re.I).splitlines()
                    if line.strip()] for i, body in passages.items()}
    content = messages[-1]["content"]
    for i, body in passages.items():
        if body:
            content = content.replace(body, "\n".join(f"L{n}: {line}" for n, line in enumerate(line_map[i], 1)), 1)
    prompt = [*messages[:-1], {**messages[-1], "content": content + request}]
    try:
        raw, _ = await graph_completion(config, prompt, ManualResponse)
        draft = ManualResponse.model_validate(_json(raw))
    except ValueError:
        return UNVERIFIED
    facts = []
    for fact in draft.facts:
        fact.sentence = re.sub(r"\[chunk:\d+\]", "", fact.sentence).strip()
        if draft.clarify:
            label, _, explanation = fact.sentence.partition(":")
            scope = {"컨트롤러 매뉴얼": "컨트롤러", "장비 매뉴얼": "장비"}.get(label.strip())
            excerpt = re.split(r"(?<=[.!?])\s+", explanation.strip(), maxsplit=1)[0]
            excerpt = re.sub(r"\s*\(PDF[^)]*쪽\)\s*$", "", excerpt).strip()
            if scope and excerpt:
                fact.sentence = f"{label}: {excerpt}"
            # A verbatim option may span PDF lines. Resolve its coordinates from the text.
            for chunk in chunks:
                source = chunk["index"]
                if not excerpt or not (
                    (scope == "컨트롤러" and source in controller_sources) or
                    (scope == "장비" and source in machine_sources)
                ):
                    continue
                normalized = ["".join(line.split()) for line in line_map[source]]
                position = "".join(normalized).find("".join(excerpt.split()))
                if position < 0:
                    continue
                end = position + len("".join(excerpt.split()))
                offset = 0
                fact.citations = []
                for n, line in enumerate(normalized, 1):
                    if offset < end and offset + len(line) > position:
                        fact.citations.append(ManualCitation(source=source, line=n))
                    offset += len(line)
                fact.sentence = f"{label}: {excerpt}"
                break
        if not fact.sentence.strip() or not fact.citations or any(
            not 1 <= c.line <= len(line_map.get(c.source, [])) for c in fact.citations
        ):
            continue
        if all(_on_off_rows_supported(fact.sentence, passages[i],
               [line_map[i][c.line - 1] for c in fact.citations if c.source == i])
               for i in {c.source for c in fact.citations}):
            facts.append(fact)
    if not facts:
        return MISSING
    prioritize_controller = parameter_question and not draft.clarify and bool(controller_sources and machine_sources)
    review_schema = ParameterEvidenceReview if prioritize_controller else EvidenceReview
    review_format = (
        "후보별로 controller_passages의 번호가 붙은 줄을 비교한다. 같은 사실이 중복되면 대표 후보 하나만 승인한다. "
        "컨트롤러가 승인할 주장의 모든 조건을 직접 뒷받침하면 기존 인용과 관계없이 controller_citations에 "
        "그 후보 id와 컨트롤러의 source 및 line을 넣는다. 장비에만 있는 조건이나 절차에는 기존 장비 인용을 유지한다. "
        "컨트롤러에 관련 언급만 있는 경우 기존 장비 인용의 타당성으로 승인 여부를 판단한다. "
        'JSON {"approved":[0],"complete":true,"controller_citations":[{"id":0,"citations":[{"source":1,"line":2}]}]}만 출력한다. '
        "교체할 인용이 없으면 controller_citations는 빈 배열이다."
        if prioritize_controller else 'JSON {"approved":[0,1],"complete":true}만 출력한다. 문장 번호는 0부터 시작한다.'
    )
    if parameter_question:
        review_format = (
            "절 제목·목차·색인만 있는 후보와 절 제목의 번호를 파라미터로 해석한 후보는 승인하지 않는다. "
            "같은 매뉴얼 안에서도 질문한 기능과 별개인 기능의 파라미터는 승인하지 않는다. " + review_format
        )
    review = [
        {"role": "system", "content": (
            "매뉴얼 답변의 독립 검토자다. 각 인용이 발췌된 본문의 앞뒤 조건·대상·예외를 확인한다. 후보의 모든 주장과 적용 조건이 "
            "선택된 인용 줄에서 입증되고 질문에 직접 관련될 때만 번호를 승인한다. 같은 주제·장비라는 이유는 부족하다. "
            "원문의 전제·예외·기준값을 누락해 범위를 넓힌 주장, 명시되지 않은 순서나 의무, 가능성을 단정한 주장, "
            "표에서 다른 행·열에 해당하는 수치, 실시간 상태에 대한 추측은 제외한다. 표에서 인용한 값은 "
            "같은 열 번호(C0,C1,C2 등)의 열 제목과 값이 모두 일치해야 한다. 스위치 이름이 다르면 "
            "범용 ON/OFF 표기로 연결하지 않는다. 절차 중 선행 단계를 생략해 단독으로 실행할 수 있다고 말하지 않는다. "
            "clarification=true이면 사용자가 기능을 선택하기 위한 요약이다. 각 원문이 어느 기능을 말하는지 식별할 수 있고 해당 질문과 관련되면 승인한다. 질문의 핵심에 답할 수 없으면 빈 배열을 반환한다. 비교 대상별로 근거가 있는지 따로 확인하고 "
            "인용에 선행 조건 A와 조작 B가 함께 있으면 후보가 B만으로 결과를 얻는다고 읽힐 때 제외한다. 질문한 대상 중 하나라도 승인된 답변에 없으면 complete=false다. "
            + review_format
        )},
        {"role": "user", "content": json.dumps({"question": question, "clarification": draft.clarify,
            "sources": {c["index"]: {"manual": c.get("manual_scope"), "name": c.get("metadata", {}).get("source_doc_name")} for c in chunks},
            "candidates": [
            {"id": i, "claim": f.sentence, "evidence": [
                {"source": c.source, "quote": line_map[c.source][c.line - 1]} for c in f.citations]}
            for i, f in enumerate(facts)
        ], "passages": {i: passages[i] for i in dict.fromkeys(c.source for f in facts for c in f.citations)
                        if not prioritize_controller or i not in controller_sources},
            **({"controller_passages": {i: dict(enumerate(line_map[i], 1)) for i in passages if i in controller_sources}}
               if prioritize_controller else {})}, ensure_ascii=False)},
    ]
    try:
        raw, _ = await graph_completion(config, review, review_schema)
        verdict = review_schema.model_validate(_json(raw), strict=True)
    except ValueError:
        return UNVERIFIED
    kept = [f for i, f in enumerate(facts) if i in verdict.approved]
    if not kept:
        return MISSING
    if isinstance(verdict, ParameterEvidenceReview):
        for replacement in verdict.controller_citations:
            if not (0 <= replacement.id < len(facts) and replacement.id in verdict.approved):
                continue
            fact = facts[replacement.id]
            citations = replacement.citations
            if citations and all(c.source in controller_sources and 1 <= c.line <= len(line_map[c.source])
                                 for c in citations) and all(
                _on_off_rows_supported(fact.sentence, passages[i],
                    [line_map[i][c.line - 1] for c in citations if c.source == i])
                for i in {c.source for c in citations}
            ):
                fact.citations = citations
        kept.sort(key=lambda fact: not any(c.source in controller_sources for c in fact.citations))
    if not parameter_question and not draft.clarify:
        return await _format_general_manual_answer(
            config, messages, question, kept, chunks, draft.incomplete or not verdict.complete,
        )
    lines = [f.sentence.strip() + " " + " ".join(f"[chunk:{i}]" for i in dict.fromkeys(c.source for c in f.citations))
             for f in kept]
    if draft.clarify and len(kept) == 2 and all(
        f.sentence.startswith(label) for f, label in zip(kept, ("컨트롤러 매뉴얼:", "장비 매뉴얼:"))
    ):
        lines.append("확인하려는 것은 첫 번째 기능인가요, 아니면 두 번째 기능인가요?")
    elif draft.incomplete or not verdict.complete or (draft.clarify and len(kept) < 2):
        lines.append(PARTIAL)
    return "\n\n".join(lines)
