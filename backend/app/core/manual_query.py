import json
import re

PARAMETER_TERM = re.compile(r"파라미터|파라메[터타]|매개변수|parameter", re.I)


def selected_manual_question(question, history):
    """Resolve a short reply only to the immediately preceding two-manual choice."""
    if not history or history[-1].get("role") != "assistant":
        return None
    answer = history[-1]["content"].strip()
    if not answer.endswith("?"):
        return None
    options = re.findall(r"(?m)^\s*(?:[-*]\s+)?\**(컨트롤러|장비)\s*매뉴얼\**\s*[:：]\s*(.+)$", answer)
    if len(options) != 2 or {scope for scope, _ in options} != {"컨트롤러", "장비"}:
        return None
    reply = re.fullmatch(
        r"(첫\s*번\s*째|두\s*번\s*째|1|2|컨트롤러|장비)\s*(?:번|쪽|기능|매뉴얼)?\s*(?:기능|매뉴얼)?"
        r"(?:입니다|이요|이예요|예요|요|으로|로)?[.!\s]*", question.strip(),
    )
    if not reply:
        return None
    choice = reply[1]
    if choice in {"컨트롤러", "장비"}:
        scope, topic = next(option for option in options if option[0] == choice)
    else:
        scope, topic = options[0 if choice.startswith(("첫", "1")) else 1]
    topic = re.sub(r"\[chunk:\d+\]|\(PDF\s*[\d~–-]+쪽\)", "", topic).strip(" *.\t")
    return f"{scope} 매뉴얼 기준으로 다음 항목을 설명해 주세요. {topic}"


def manual_query_messages(question, history):
    instruction = (
        "현재 질문을 CNC 매뉴얼 검색용 독립 질문으로 복원한다. "
        "현재 질문만으로 대상과 작업이 명확하거나 주제가 바뀌면 원문을 그대로 반환한다. "
        "생략되었거나 지시어로 표현된 장비 부위, 작업, 조건만 대화에서 찾아 보완한다. "
        "매뉴얼 선택 질문에 대한 답이면 선택한 매뉴얼 종류와 원래 질문의 주제를 함께 복원한다. "
        "현재 질문이 바꾼 상태와 부정, 사용자가 제시한 식별자는 그대로 보존한다. "
        "답변이나 원인 후보를 쓰지 말고, 이전 답변의 추측, 예시 알람·신호 번호를 끌어오지 않는다. "
        'JSON 객체 {"query":"검색할 질문"}만 반환한다.'
    )
    return [
        {"role": "system", "content": instruction},
        {"role": "user", "content": json.dumps({"대화": history, "현재 질문": question}, ensure_ascii=False)},
    ]
