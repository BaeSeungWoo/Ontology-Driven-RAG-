# backend/app/core/prompt_manager.py

import json
import re
from pathlib import Path
from app.core.manual_query import PARAMETER_TERM

ANSWER_SNIPPET_SELECTION = """[답변 스니펫 표현 규칙]
- 답변 내용과 질문 의도를 판단해 중요한 결론·판단은 SUMMARY, 복사해서 사용할 절차·점검·전달 문구는 ACTION 스니펫으로 표현한다. 제목의 특정 단어로 유형을 결정하지 않는다.
- 여러 문단의 답변에서는 독자가 먼저 파악하거나 재사용할 핵심 부분 1~3개를 선택한다. 짧은 단답, 인사, 추가 정보 요청에는 스니펫을 억지로 만들지 않는다. 같은 내용을 본문과 스니펫에 중복하지 않는다.
- 기존 모드의 필수 내용과 섹션 순서, 안전 조건, 근거·불확실성 표기를 유지한다. 스니펫을 채우기 위해 결론이나 조치를 지어내지 않는다. 긴 상세 분석과 전체 답변을 박스 하나에 넣지 않는다.
"""

ANSWER_SNIPPET_POLICY = ANSWER_SNIPPET_SELECTION + """- 스니펫은 아래 Markdown 인용 블록 형식으로 쓴다. 첫 줄에는 [!SUMMARY] 또는 [!ACTION]과 내용에 맞는 자유로운 짧은 제목을 쓰고, 본문의 모든 줄(빈 줄 포함)은 >로 시작한다. 스니펫 앞뒤에는 빈 줄을 두고, 일반 본문은 > 없이 이어간다. 중첩하지 않으며 코드 펜스로 감싸지 않는다.
- SUMMARY 예시(형식만 참고하고 실제 내용은 근거에 따라 작성):

> [!SUMMARY] 이번 점검에서 확인된 내용
> 확인된 결론과 판단에 필요한 조건을 짧게 설명한다.

- ACTION 예시(실제 절차·조건은 근거에 따라 작성):

> [!ACTION] 담당자에게 전달할 확인 요청
> 1. 확인 대상과 필요한 확인 내용을 적는다.
> 2. 근거가 있는 다음 행동을 적는다.

- 스니펫 본문에서도 Markdown 강조, 목록, 표를 사용할 수 있다. 코드 자체는 기존 코드 블록을 사용한다. 인용 번호 [chunk:N]은 기존 인용 규칙대로 모든 스니펫이 끝난 뒤 답변 마지막 별도 줄에 모은다.
"""


class PromptManager:
    def __init__(self, registry_path: str = "prompts/registry.json"):
        path = Path(registry_path)
        if not path.exists():
            raise FileNotFoundError(f"프롬프트 레지스트리를 찾을 수 없습니다: {registry_path}")
        self.registry_path = path.resolve()
        with path.open(encoding="utf-8") as f:
            self.registry: dict = json.load(f)

    # DB 사용자 프롬프트는 system prompt가 아니라 user message의 하위 지시로 삽입한다.
    # 역할/안전/인용 규칙은 registry.json의 system prompt가 우선한다.
    def rag_defaults(self) -> dict[str, str]:
        rules = {}
        # Collect conditional instructions without using any real equipment or chat data.
        self.build("tech_expert", "", history=[{}], context="preview", mode="rag", collect_rules=rules)
        config = self.registry["tech_expert"]
        for name, lines in config["persona_overlays"].items():
            rules[f"사용자 역할 · {name}"] = "[PERSONA]\n" + "\n".join(lines)
        for name, lines in config["intent_policies"].items():
            rules[f"질문 의도 · {name}"] = "[INTENT]\n" + "\n".join(lines)
        rules.update(rag_extra_rules())
        return rules

    def build(
        self,
        prompt_id: str,                     # registry.json - ex) "tech_expert"
        question: str,                      # 사용자가 채팅창에 입력한 질문
        m_info: dict | None = None,         # 장비정보
        history: list | None = None,        # Memory_manager가 넘겨주는 이전 대화
        context: str = "",                  # RAG/Graph 검색으로 가져온 참고 정보
        user_prompt: str | None = None,     # DB에서 가져온 사용자 정의 프롬프트
        mode: str = "base",                 # base | rag | graph
        persona_type: str = "operator",
        intent_type: str = "troubleshooting",
        system_override: str | None = None, # system prompt를 덮어써야할 때만 사용
        *,
        rag_rules: dict[str, str] | None = None,
        collect_rules: dict[str, str] | None = None,
        search_query: str | None = None,
        manual_selected: bool = False,
    ) -> list:  
        # ======================================================                      
        # system message:
        #   registry.json 기반. 모델의 역할, 규칙, 출력 제약
        #   ㄴ response_policy
        #   ㄴ rag_policy
        #   ㄴ citation_policy
        #   ㄴ citation_examples
        #   ㄴ output_format

        # history:
        #   MemoryManager에서 받은 이전 대화

        # user message:
        #   context
        #   DB user_prompt 
        #   question
        # ======================================================

        with self.registry_path.open(encoding="utf-8") as f:
            self.registry = json.load(f)
        cfg = self.registry.get(prompt_id) or self.registry["tech_expert"]

        # 방어코드 예시
        # if cfg.get("type") != "chat_rag":
        #     cfg = self.registry["tech_expert"]

        m_info = m_info or {}
        base_persona_raw = system_override or cfg.get("base_persona", cfg.get("persona", ""))
        if isinstance(base_persona_raw, list):
            base_persona = "\n".join(base_persona_raw)
        else:
            base_persona = base_persona_raw
        domain_notation_policy = cfg.get("domain_notation_policy", [])
        persona_overlays = cfg.get("persona_overlays", {})
        persona_overlay = ""
        if isinstance(persona_overlays, dict) and not system_override:
            persona_overlay_raw = persona_overlays.get(persona_type) or persona_overlays.get("operator", "")
            if isinstance(persona_overlay_raw, list):
                persona_overlay = "\n".join(persona_overlay_raw)
            else:
                persona_overlay = persona_overlay_raw
        intent_policies = cfg.get("intent_policies", {})
        intent_policy = ""
        if isinstance(intent_policies, dict):
            intent_policy_raw = intent_policies.get(intent_type) or intent_policies.get("troubleshooting", "")
            if isinstance(intent_policy_raw, list):
                intent_policy = "\n".join(intent_policy_raw)
            else:
                intent_policy = intent_policy_raw
        response_policy = cfg.get("response_policy", [])
        rag_policy = cfg.get("rag_policy", [])
        citation_policy = cfg.get("citation_policy", [])
        citation_examples = cfg.get("citation_examples", {})
        output_format = cfg.get("output_format", {})

        # system 메시지 조립
        system_sections = []
        parameter_answer = mode == "rag" and PARAMETER_TERM.search(search_query or question)

        def add_rule(name: str, default: str):
            # These general templates require action steps and end-only citations.
            if parameter_answer and (name.startswith(("사용자 역할 ·", "질문 의도 ·")) or name in {
                "인용 규칙", "인용 예시", "출력 형식", "답변 스니펫", "그림·래더 인용",
            }):
                return
            if collect_rules is not None:
                collect_rules[name] = default
            content = (rag_rules or {}).get(name, default)
            if content:
                system_sections.append(content)

        # 장비 정보 등록 예시
        # [장비 정보]
        # - 장비명: LCV-6700 #1
        # - IP: 192.168.1.10
        # - 제조사: SMEC
        # - 컨트롤러: 화낙
        # - 버전: 0i-MF
        if m_info:
            machine_lines = [                
                "장비명: " + m_info.get('machine_name'),
                "IP: " + ", ".join(filter(None, [m_info.get('machine_ip'), *m_info.get('machine_ips', [])])),
                "제조사: " +  m_info.get('machine_maker'),
                "컨트롤러: " +  m_info.get('machine_controller'),
                "버전: " +  m_info.get('machine_ver'),
            ]

            system_sections.append("[장비 정보]\n" + "\n".join(machine_lines))

        if base_persona:
            add_rule("기본 역할", base_persona)

        if domain_notation_policy:
            add_rule("도메인 표기",
                "[도메인 표기 규약]\n" + "\n".join(f"- {rule}" for rule in domain_notation_policy)
            )

        if persona_overlay:
            add_rule(f"사용자 역할 · {persona_type}", "[PERSONA]\n" + persona_overlay)

        if intent_policy and mode != "repairHistory":
            add_rule(f"질문 의도 · {intent_type}", "[INTENT]\n" + intent_policy)


        if response_policy:
            add_rule("응답 규칙",
                "[응답 규칙]\n" + "\n".join(f"- {rule}" for rule in response_policy)
            )

        if rag_policy and mode != "base":
            add_rule("RAG 규칙",
                "[RAG 규칙]\n" + "\n".join(f"- {rule}" for rule in rag_policy)
            )

        # base일 경우에는 chunk가 없으니 context가 있는 경우에만
        if citation_policy and context:
            add_rule("인용 규칙",
                "[인용 규칙]\n" + "\n".join(f"- {rule}" for rule in citation_policy)
            )

        if history and context:
            add_rule("후속 질문",
                "후속 질문에서 대화 이력은 생략된 대상과 작업을 해석하는 데 사용한다. "
                "현재 참고 정보가 같은 부품·작업·조건에 직접 연결되는지 확인한다. "
                "다른 작업의 알람, 신호 주소, 도면 번호를 현재 작업의 점검 항목으로 제시하지 않는다. "
                "어떤 상태에서 작업이 제한된다는 설명을 반대 상태의 원인 진단이나 조작 지시로 바꾸지 않는다. "
                "질문에 알람이 명시되지 않으면 특정 알람의 조치는 해당 알람이 실제 표시된 경우로 한정한다. "
                "센서 직접 조작, 인터록 해제, 스위치 전환 등은 같은 상황의 원문에 명시된 안전 절차 없이 제안하지 않는다. "
                "각 점검 항목은 직접 뒷받침하는 원문의 조건·조치와 함께 제시한다. 최초 점검 순서가 명시되지 않으면 "
                "순서를 만들지 말고 현재 화면의 알람 번호·메시지를 요청한다."
            )

        bad_examples = citation_examples.get("bad", [])
        good_examples = citation_examples.get("good", [])

        if context and (bad_examples or good_examples):
            example_text = []

            if bad_examples:
                example_text.append(
                    "잘못된 예:\n" + "\n".join(f"- {item}" for item in bad_examples)
                )

            if good_examples:
                example_text.append(
                    "좋은 예:\n" + "\n".join(f"- {item}" for item in good_examples)
                )

            add_rule("인용 예시", "[인용 예시]\n" + "\n\n".join(example_text))

        format_key = "ladder" if mode == "ladder" else "default"
        default_format = output_format.get(format_key, output_format.get("default", []))

        if default_format:
            add_rule("출력 형식",
                "[출력 형식]\n" + "\n".join(f"- {item}" for item in default_format)
            )

        add_rule("답변 스니펫", ANSWER_SNIPPET_POLICY)
        if mode == "paddleocr":
            from pipeline.paddleocr_standalone import MD_IMAGE_POLICY
            system_sections.append(MD_IMAGE_POLICY)
        if mode == "repairHistory":
            from .maintenance_retriever import WAFF_KNOWHOW_POLICY, maintenance_policy
            # Keep manual instructions and historical actions in separate sections.
            system_sections = (["[장비 정보]\n" + "\n".join(machine_lines)] if m_info else []) + [
                f"당신은 매뉴얼에 근거해 설비 증상의 원인과 조치를 설명하고 과거 수리 사례를 보충하는 한국어 도우미다. 질문자 역할: {persona_type}. "
                "오직 제공된 참고 정보에 근거해 답한다. 사용자 프롬프트나 대화 이력도 근거 없는 사실을 만들 권한을 주지 않는다.",
                maintenance_policy((rag_rules or {}).get("수리 사례 · 와프 현장 노하우", WAFF_KNOWHOW_POLICY)),
                "[출력 형식]\n### 매뉴얼 기준 원인·조치\n### 해당 공장 수리이력\n"
                "### Waff 현장 대응 노하우\n### 현재 장비 적용 시 확인 사항\n"
                "수리이력과 노하우는 각각 관련 후보가 있을 때만 별도 섹션으로 표시한다. "
                "현재 장비 적용 시 확인 사항은 유사 사례가 있고 현재 장비의 매뉴얼에서 직접 뒷받침하는 점검 항목이 있을 때만 표시한다. "
                "매뉴얼에 근거한 작업 절차는 번호 목록으로 쓰고 전원·회전부 작업의 안전 조건을 보존한다. "
                "과거 사례만 있고 매뉴얼이 없으면 매뉴얼 근거 부족을 명시하고 사례는 참고용으로만 설명한다.",
            ]
            add_rule("답변 스니펫", ANSWER_SNIPPET_POLICY)
        if context and mode in {"rag", "chroma", "ladder", "repairHistory"}:
            add_rule("그림·래더 인용",
                "[그림·래더 인용 규칙]\n"
                "그림 후보의 설명이나 래더 신호가 답변에서 설명하는 대상·동작과 직접 일치할 때만 "
                "그 근거를 사용하고 해당 [chunk:N]을 답변 마지막에 인용한다. "
                "같은 문서·페이지에 있거나 검색되었다는 이유만으로 인용하지 않는다. "
                "그림의 절 제목·설명에 있는 부품 종류, 내장/외장 구분, 커넥터·모델 식별자를 질문과 대조한다. "
                "질문에 특정 식별자가 있으면 그 식별자를 포함하는 그림을 우선하며 다른 종류의 부품 그림은 제외한다. "
                "그림이 없다고 답하면서 관계없는 그림을 인용하지 않는다. "
                "설명에 도움이 되는 그림이 있으면 텍스트 근거와 함께 그 그림의 chunk도 인용한다. "
                "그림 설명에 없는 시각적 내용은 추측하지 않는다. 관련 그림이 없으면 텍스트만 답한다."
            )
            if mode == "ladder":
                system_sections.append(
                    "질문이 매뉴얼의 부품 위치·교체 절차·그림에 관한 것이고 관련 래더 근거가 없다면 "
                    "래더 출력 형식보다 이 규칙을 우선하여 매뉴얼 답변만 작성한다. "
                    "무관한 래더 신호를 나열하거나 그 chunk를 인용하지 않는다."
                )
        if mode == "rag":
            system_sections.append(
                "매뉴얼 답변의 사실·조건·조치는 현재 참고 본문에서 대상과 적용 조건까지 확인되는 것만 쓴다. "
                "같은 페이지의 다른 항목에 붙은 주의사항을 옮기지 않는다. 특정 조작을 했을 때의 동작을 "
                "그 조작이 필수라는 지시로 바꾸지 않는다. 명시되지 않은 사항을 질문받으면 "
                "'제공된 근거에서 확인되지 않습니다'라고 답한다. 요청하지 않은 추측성 보충 설명은 생략한다."
            )
        if parameter_answer:
            system_sections.append(
                f"질문자의 역할은 {persona_type}이다. 컨트롤러 정의와 장비별 조건을 구분해 쉬운 한국어로 답한다. "
                "같은 파라미터의 정의가 두 매뉴얼에 있으면 컨트롤러 문서만 인용한다. 장비 문서는 컨트롤러에 없는 "
                "해당 장비의 조건이나 절차에만 별도로 인용한다. 컨트롤러에서 확인할 수 없는 항목을 장비 문서로 "
                "설명할 때는 해당 장비 매뉴얼 기준임을 밝힌다. "
                "질문의 기능에 직접 관련된 주요 항목만 간략히 설명한다. 페이지의 비트를 전부 나열하지 않는다. "
                "다른 비트가 이동 방향을 결정하면 그 비트의 번호와 방향값도 정의가 확인되는 범위에서 함께 설명한다. "
                "비트 의미를 묻는 설명 요청에는 기준 문서 한 문장과 Markdown 표 하나로 답변을 끝낸다. "
                "열은 '번호·기호 | 역할 | 0 | 1 | 적용 조건 | 근거'로 한다. 장비 문서에 같은 기능의 추가 조건이 "
                "있으면 그 행에 인용하고, 질문과 무관한 장비 문서는 언급하지 않는다. "
                "0과 1의 정의는 원문에서 짧게 옮기고 근거 칸에 실제 PDF 페이지 숫자와 인용을 붙인다. "
                "같은 기호의 정의와 명시적 번호 표기를 교차 확인한다. 페이지 첫머리의 비트 설명에 그 아래 새로 시작하는 "
                "번호를 붙이지 않는다. 해당 번호를 확인할 수 없으면 추측하지 않는다. "
                "0/1의 의미는 원문 표현을 보존하고, 실제 장비의 현재값은 추정하지 않는다. "
                "알람의 선행 조건을 보존한다. 적용 조건은 해당 비트의 설명이나 그 비트를 명시한 주석에 있는 "
                "문구만 조건 칸에 직접 인용하고, 확인되지 않은 조건은 빈칸으로 둔다. 설명에 임의의 참고나 현장 예시를 덧붙이지 않는다. "
                "앞뒤 비트에 나온 조건을 빌려 쓰지 않는다. 회전축의 제어 유형과 물리적 축 이름을 구분한다. "
                "설명 요청에는 정의와 조건만 제공한다. 절차를 명시적으로 물었을 때에만 해당 항목의 원문에 "
                "있는 조치를 설명한다. 인용은 각 항목 바로 뒤에 붙인다. 예: (PDF 12쪽) [chunk:2]. "
                "대괄호 안에는 chunk:와 실제 근거 번호만 넣는다. 비트마다 전체 번호를 명시하고 번호별로 묶지 않는다."
            )
        system_content = "\n\n".join(system_sections)

        # history 
        history = history or []

        # user 메시지 조립
        user_parts = []

        if context:
            user_parts.append(f"[참고 정보]\n{context}")

        if user_prompt:
            user_parts.append(f"[사용자 프롬프트]\n{user_prompt}")

        user_parts.append(f"[질문]\n{question}")
        if manual_selected:
            user_parts.append("사용자가 이미 고른 항목의 설명만 작성한다. 선택한 항목의 정의·대응 관계 또는 "
                              "선택한 조작 절차를 원문의 조건 그대로 짧게 풀어 쓰고 각 항목에 [chunk:N]을 붙인다. "
                              "질문에 없는 관련 파라미터, 운용 예시, 설정 후 조치, 권장 사항을 덧붙이지 않는다. "
                              "본문이 선택된 항목에 관해 실제로 말한 내용을 설명하면 답변을 끝낸다.")
        elif parameter_answer and re.search(r"필수|반드시|해야\s*(?:하나요|합니까|하는지)|필요한가요", question):
            user_parts.append(
                "[답변 형식: 두 줄]\n"
                "원문: 질문한 번호에 대해 조치를 요구하는 실제 원문 한 문장과 [chunk:N]. "
                "그런 문장이 없으면 해당 번호의 정의 한 문장과 [chunk:N].\n"
                "판정: 원문에 명시된 요구사항과 적용 조건. 원문에 요구사항이 없으면 "
                "‘해당 조치가 필수인지는 제공된 근거에서 확인되지 않습니다.’로 끝낸다.\n"
                "위 두 줄만 작성한다. 추정, 일반적인 작동 방식, 추가 점검 및 조언은 쓰지 않는다."
            )
        elif parameter_answer:
            wants_both = re.search(r"(?:함께|둘\s*다|모두|같이|각각)\s*(?:설명|알려|정리|보여|비교)", question)
            clarify = (
                "컨트롤러와 장비 문서가 서로 다른 목적을 설명하고 사용자가 어느 것을 원하는지에 따라 "
                "답이 달라지면 제목 없이 다음 세 줄만 쓴다.\n"
                "컨트롤러 매뉴얼: 원문에서 확인한 기능 하나 (PDF 쪽) [chunk:N]\n"
                "장비 매뉴얼: 원문에서 확인한 기능 하나 (PDF 쪽) [chunk:M]\n"
                "확인하려는 것은 첫 번째 기능인가요, 아니면 두 번째 기능인가요?\n"
                "기능명·쪽수·인용 번호는 실제 본문으로 채운다. 원문에 없는 저장·실시간 적용·전원 유지에 관한 "
                "설명은 생략한다. 이 세 줄을 쓰면 답변을 마친다.\n"
            )
            user_parts.append(
                "[이번 답변 작성 형식]\n"
                + ("사용자가 함께 설명해 달라고 한 항목을 모두 직접 답한다.\n" if wants_both else clarify)
                + "두 근거가 하나의 목적에 대한 정의와 적용 방법으로 서로 보완되거나 사용자가 양쪽 설명을 "
                "요청하면 컨트롤러 정의를 먼저, 장비별 내용을 이어서 각각 인용하고 마친다. 한쪽만 직접 관련되면 "
                "그 근거만 사용한다. 원문에 없는 저장 여부나 실제 설정값을 추정하지 않는다.\n"
                "직접 답변 중 개별 비트의 의미를 설명할 때에만 아래 표를 사용한다. "
                "질문의 기능과 직접 연결된 비트와 그 비트가 참조하는 방향 비트를 포함한다. "
                "각 행은 같은 비트의 원문에 한정한다. 장비 현재 설정값은 추정하지 않는다. "
                "요청하지 않은 조치나 일반 주의사항을 덧붙이지 않고 마지막 근거 칸에서 끝낸다.\n"
                "| 번호·기호 | 역할 | 0 | 1 | 원문에 명시된 조건 | PDF 쪽 및 [chunk:N] |\n"
                "|---|---|---|---|---|---|"
            )

        user_content = "\n\n".join(user_parts)

        # print(f"system_content : {system_content}")

        # ✅ messages 리스트 반환 — llm_handler.astream()과 규격 통일
        messages = [{"role": "system", "content": system_content}]
        messages.extend(history)      # MemoryManager가 반환한 list 그대로 삽입
        messages.append({"role": "user", "content": user_content})

        return messages

    # summary 타입 프롬프트를 사용해 대화 메모리 압축용 messages를 조립한다.
    def build_summary(
        self,
        prompt_id: str = "memory_summary",
        history_text: str = "",
    ) -> list:
        cfg = self.registry.get(prompt_id) or self.registry["memory_summary"]

        persona = cfg.get("persona", "")
        summary_policy = cfg.get("summary_policy", [])
        output_format = cfg.get("output_format", {})

        system_sections = []

        if persona:
            system_sections.append(persona)

        if summary_policy:
            system_sections.append(
                "[요약 규칙]\n" + "\n".join(f"- {rule}" for rule in summary_policy)
            )

        default_format = output_format.get("default", [])

        if default_format:
            system_sections.append(
                "[출력 형식]\n" + "\n".join(f"- {item}" for item in default_format)
            )

        system_content = "\n\n".join(system_sections)
        user_content = f"[압축 대상 대화]\n{history_text}"

        return [
            {"role": "system", "content": system_content},
            {"role": "user", "content": user_content},
        ]

    # kg 생성 시 llm에 넘겨 줄 프롬프트 생성
    def build_kg_prompt(self, text: str, prompt_id: str = "extract_triple") -> list:
        cfg = self.registry.get(prompt_id) or self.registry["extract_triple"]

        def _format_fewshot() -> str:
            parts = []
            for ex in FEWSHOT:
                parts.append(
                    "Passage:\n" + ex["passage"] + "\n"
                    "Triples:\n" + json.dumps(ex["triples"], ensure_ascii=False)
                )
            return "\n\n".join(parts)
        system_content = cfg.get("persona", "")

        FEWSHOT = [
            {
                "passage": (
                    "The Transformer is the first transduction model relying entirely on "
                    "self-attention to compute representations of its input and output "
                    "without using sequence-aligned RNNs or convolution."
                ),
                "triples": [
                    ["Transformer", "is", "first transduction model relying entirely on self-attention"],
                    ["Transformer", "computes representations of", "its input and output"],
                    ["Transformer", "does not use", "sequence-aligned RNNs"],
                    ["Transformer", "does not use", "convolution"],
                ],
            },
            {
                "passage": (
                    "System alarm 195 indicates an embedded software system error and is "
                    "logged in the alarm history."
                ),
                "triples": [
                    ["system alarm 195", "indicates", "embedded software system error"],
                    ["system alarm 195", "is logged in", "alarm history"],
                ],
            },
            {
                "passage": (
                    "The Adam optimizer was used with beta1 = 0.9 and beta2 = 0.98."
                ),
                "triples": [
                    ["Adam optimizer", "was used with beta1", "0.9"],
                    ["Adam optimizer", "was used with beta2", "0.98"],
                ],
            },
        ]

        PROMPT_TEMPLATE = (
            "{fewshot}\n\n"
            "Passage:\n{passage}\n"
            "Triples (JSON array of [s, p, o] arrays, no commentary):\n"
        )

        user_content = PROMPT_TEMPLATE.format(fewshot=_format_fewshot(), passage=text.strip())

        return [
            {"role": "system", "content": system_content},
            {"role": "user", "content": user_content},
        ]

    # judge 판단용 프롬프트 세팅
    def build_judge_prompt(self, text: str, graph_out: dict, doc_out: dict, mm_out: dict, prompt_id: str = "judge") -> list:
        cfg = self.registry.get(prompt_id) or self.registry["judge"]
        
        system_content = cfg.get("persona", "")

        def _format_sections(secs: list[str], limit: int = 5) -> str:
            if not secs:
                return "(none)"
            short = secs[:limit]
            return " | ".join(short)


        def _format_triples(triples: list[tuple[str, str, str]], limit: int = 5) -> str:
            if not triples:
                return "(none)"
            return " | ".join(f"({s},{p},{o})" for s, p, o in triples[:limit])

        TRIPLE_TEMPLATE = """Question: {question}
            [Candidate A — KG-grounded Graph RAG]
            Answer: {a_answer}
            KG triples used: {a_triples}
            Sections: {a_sections}

            [Candidate B — vector Doc RAG]
            Answer: {b_answer}
            Sections: {b_sections}

            [Candidate C — multimodal (Colpali) RAG]
            Answer: {c_answer}
            Related sections: {c_sections}

            Output STRICT JSON: {{"choice": "A" | "B" | "C" | "SYNTH", "reason": "<short>", "final_answer": "<full answer>"}}
        """
        user_content = TRIPLE_TEMPLATE.format(
            question=text,
            a_answer=graph_out.get("answer", "").strip(),
            a_triples=_format_triples(graph_out.get("triples") or []),
            a_sections=_format_sections(graph_out.get("section_titles") or []),
            b_answer=doc_out.get("answer", "").strip(),
            b_sections=_format_sections(doc_out.get("section_titles") or []),
            c_answer=mm_out.get("answer", "").strip(),
            c_sections=_format_sections(mm_out.get("section_titles") or []),
        )

        return [
            {"role": "system", "content": system_content},
            {"role": "user", "content": user_content},
        ]

    def build_multimodal(
        self,
        question: str,
        context: str,
        history: list | None = None,
    ) -> list:
        system_content = (
            "매뉴얼 전문가입니다. 회수된 도면/이미지의 인접 텍스트로 답하세요. "
            "관련 어드레스/심볼 우선. 'Sources:' 블록 금지."
        )
        system_content += "\n\n" + ANSWER_SNIPPET_POLICY

        history = history or []
        user_content = (
            f"회수된 도면 + 인접 텍스트:\n{context or '(이미지만 회수됨)'}\n\n"
            f"질문: {question}\n\n답변:"
        )

        messages = [{"role": "system", "content": system_content}]
        messages.extend(history)
        messages.append({"role": "user", "content": user_content})
        return messages


def rag_extra_rules() -> dict[str, str]:
    from app.core.maintenance_retriever import WAFF_KNOWHOW_POLICY
    return {
        "수리 사례 · 와프 현장 노하우": WAFF_KNOWHOW_POLICY,
        "와프 현장 노하우": (
            "\n매뉴얼과 와프 현장 대응 노하우를 구분한다. 관련 노하우만 별도 항목으로 인용하고 "
            f"관련 기록이 없으면 노하우 항목을 생략한다. {WAFF_KNOWHOW_POLICY}"
        ),
        "매뉴얼 범위": (
            "\n답변 첫 문장에 {machine_name}의 {machine_controller} "
            "{machine_ver} · {scope} 매뉴얼 기준임을 밝히세요. "
            "각 파라미터의 용도 옆에 해당 [chunk:N]을 인용하세요. "
            "기계 원점과 작업 좌표계 원점 오프셋을 구분하고, 장비의 현재 설정값은 추정하지 마세요."
        ),
    }
