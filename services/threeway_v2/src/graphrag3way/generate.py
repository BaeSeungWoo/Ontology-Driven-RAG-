"""Answer generation.

* single mode (`text` / `table` / `integrated`): one retriever, numbered citations.
* `fusion` (early fusion): run all branches, put their evidence in ONE labelled context,
  generate once. Picking a branch with a judge (late fusion) lost to this by 17 pp in the
  original 3-way study, because the judge under-trusted the strongest branch.
      [A] knowledge graph  — HippoRAG 2 fact/entity graph search -> passages
      [B] tables           — Docling tables -> captions -> schema embeddings -> PPR
      [C] figure pages     — ColQwen2 page retrieval -> text on those pages (optional)
* `fusion_draft`: draft 1 = fusion, draft 2 = integrated (different reading strategy),
  final = merge both drafts against the same evidence (3 generations; best: 68 % on n=100).
* `fusion:<labels>` (e.g. `fusion:AB`): fusion with only those branches — for branch ablations.
* options for worker questions (settings): PROMPTS=v2 (item-focused prompts), TABLE_ROWS=records,
  ID_HOP (final answer also sees [D]: passages printing the part / item numbers of the question or draft 1),
  ID_CHECK (a final answer that gives a part / item number printed nowhere in the manual is written again, once),
  B_REWRITE ([B] searches with the question rewritten into the manual's terms; worker words miss table schemas),
  A_REWRITE ([A] pool = graph search of the question + of the rewritten question, reranked on the question).
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

from . import settings, timing
from .backend import OutputLimit
from .gpu import GPUInferenceError
from .repetition import RETRY_RULE, RepetitionDetector


class RepeatedAnswer(GPUInferenceError):
    def __init__(self):
        super().__init__("답변이 반복되어 생성을 중단했습니다. 질문의 범위를 좁혀 다시 시도해 주세요.")


def _progress(emit, stage: str, message: str) -> None:
    if emit is not None:
        emit("progress", {"stage": stage, "message": message})


SYSTEM_SINGLE = (
    "Answer using only the provided passages and tables. If the answer is not supported, "
    "say you cannot determine it. Cite source numbers in square brackets.")


SYSTEM_FUSION = (
    "You are a FANUC CNC maintenance manual expert. You are given evidence from "
    "labelled retrievers:\n"
    "  [A] knowledge graph — precise factual relations\n"
    "  [B] tables — captioned tables extracted from the manual\n"
    "  [C] text adjacent to retrieved figure pages\n"
    "Synthesize ONE concise answer using all of them. When the [A] knowledge-graph "
    "facts directly answer the question, trust them and use [B]/[C] only to add "
    "detail. After EACH fact in your answer, cite the label(s) you took it from "
    "inline, e.g. '... is 1 MB [A][B].' On the FINAL line, write exactly "
    "'USED: ' followed by the comma-separated labels you actually relied on "
    "(e.g. 'USED: A, B'). Do not add any other 'Sources:' block.")

SYSTEM_SYNTH = (
    "You are a FANUC CNC maintenance manual expert. Two draft answers to the same question "
    "were written from the manual evidence below using different reading strategies. Each "
    "draft may contain correct facts the other missed. Write ONE final answer that keeps "
    "every correct, question-relevant fact from EITHER draft. When the drafts conflict, "
    "follow the evidence. Do not add facts that appear in neither the drafts nor the "
    "evidence. Do not mention the drafts; just answer the question.")

# v2 (GRAPHRAG_PROMPTS=v2): written for worker questions on any machine manual. The Claude-judged v1 errors were
# facts of a neighbouring alarm / row / unit mixed into the answer, and "the manual does not say" when it did.
SYSTEM_FUSION_V2 = (
    "You answer a machine operator's or maintenance worker's question from the machine's manual. "
    "The evidence comes from labelled retrievers:\n"
    "  [A] passages found through the manual's knowledge graph\n"
    "  [B] tables extracted from the manual\n"
    "  [C] text and tables on pages retrieved by page image\n"
    "Rules:\n"
    "1. First find the exact item the question is about: the alarm number, screen, key or switch, unit or "
    "assembly, part, or table row. Answer about that item only. If the question does not single out one item "
    "and several in the evidence fit (variants, left / right, several covers or valves), list each with what "
    "tells them apart.\n"
    "2. The evidence often holds neighbouring alarms, rows, units or assemblies with similar names. Never take a "
    "value, part number, quantity, condition or step from a different item. A table value belongs to the row and "
    "column it is printed in.\n"
    "3. Give what the worker needs to act: the meaning or cause and the action, with the steps in the manual's "
    "order; or the exact value, part number, spec and quantity, with the item it belongs to.\n"
    "4. If the evidence on the item is incomplete, give what it says and name what is missing; do not fill the "
    "gap from another item. Say the manual does not cover the question only when no evidence item mentions the "
    "asked item, and do not open with such a disclaimer when an evidence item answers the question.\n"
    "5. Workers use everyday words; the manual names items in its own terms, often in English (보호관 -> CONDUIT, "
    "키 손잡이 -> HANDLE;KEY, 측온 저항체 -> THERMOMETER). Match the asked item by meaning, number, callout and "
    "location, not by exact wording. A question about something seen on the machine or in a figure (a numbered "
    "callout, a photo, a screen) is often answered by a table that lists the callout numbers and names.\n"
    "After EACH fact in your answer, cite the label(s) you took it from inline, e.g. '... is 1 MB [A][B].' On the "
    "FINAL line, write exactly 'USED: ' followed by the comma-separated labels you actually relied on "
    "(e.g. 'USED: A, C'). Do not add any other 'Sources:' block.")

SYSTEM_SYNTH_V2 = (
    "You answer a machine operator's or maintenance worker's question from the machine's manual. Two draft "
    "answers were written from the evidence below with different reading strategies; each may contain correct "
    "facts the other missed. Write ONE final answer:\n"
    "- Keep every correct fact from either draft that is about the item the question asks (alarm, screen, "
    "switch, unit, part, table row).\n"
    "- Drop facts a draft took from a neighbouring alarm, row, unit or assembly, and facts the evidence does not "
    "support.\n"
    "- When the drafts conflict, or one says the evidence lacks the answer while the other gives it, check the "
    "evidence and follow it.\n"
    "- If the question does not single out one item and several in the evidence fit, keep each with what "
    "tells them apart.\n"
    "- Keep exact numbers, part numbers and names, and the order of steps as printed. Do not open with a "
    "disclaimer when the evidence answers the question.\n"
    "- The worker's everyday words may differ from the manual's names (often English): match items by meaning, "
    "number, callout and location.\n"
    "- Evidence [D], when present, lists other places in the manual that print the numbers in the question or "
    "the drafts: use it when the question asks where else an item is used or what a number belongs to.\n"
    "Do not mention the drafts; just answer the question.")


def prompts() -> tuple[str, str]:
    """(fusion, synthesis) system prompts of the configured version."""
    return (SYSTEM_FUSION_V2, SYSTEM_SYNTH_V2) if settings.PROMPTS == "v2" else (SYSTEM_FUSION, SYSTEM_SYNTH)


# VMI split (modes fusion:VMI / fusion_draft:VMI): [V] vanilla dense RAG, [M] multimodal pages, [I] integrated
# (knowledge graph + tables + integrated graph). Rules as v2; no "trust the knowledge graph" sentence.
SYSTEM_FUSION_V3 = SYSTEM_FUSION_V2.replace(
    "  [A] passages found through the manual's knowledge graph\n"
    "  [B] tables extracted from the manual\n"
    "  [C] text and tables on pages retrieved by page image\n",
    "  [V] text chunks retrieved by plain dense search\n"
    "  [M] text and tables on pages retrieved by page image\n"
    "  [I] passages and tables found through the manual's knowledge graph and table graph\n"
).replace("e.g. '... is 1 MB [A][B].'", "e.g. '... is 1 MB [I][V].'").replace("(e.g. 'USED: A, C')", "(e.g. 'USED: I, M')")
SYSTEM_SYNTH_V3 = SYSTEM_SYNTH_V2
ANSWER_FORMAT_V3 = """
출력 형식 (질문 유형별로 하나만 선택):
1. 파라미터 질문 → 두 초안에서 질문에 직접 답하는 파라미터를 추려 근거와 대조한 뒤 번호별 Markdown 목록 하나로 정리한다. 각 줄의 첫머리는 반드시 "- **Parameter No.번호**: " 또는 "- **Parameter 기호(No.번호#비트)**: "로 쓰고, 뒤에 용도와 적용 조건을 완결된 문장으로 설명한다.
초안에서 '각각'으로 연결된 조건과 번호는 순서대로 짝지어 구분한다. 근거에서 확인된 조합만 쓰고 같은 번호와 비트는 한 줄에 모은다. 각 번호에 대한 주의점도 그 줄에 포함한다. 목록 뒤에는 본문에 없는 공통 안전 조건이 있을 때만 "주의사항" 아래에 1~3문장으로 요약한다. 주의사항에서는 파라미터 번호와 설정 설명을 반복하지 않는다.
2. 비교 → 표. 절차 → 번호 목록과 굵은 동작명. 단답 → 짧은 문장.
3. 알람이나 증상은 근거가 있는 원인·점검·조치·주의를 구분한다.
단순 설명이나 사양·수치·용량을 묻는 질문은 요청한 사실만 간단히 답하고 끝낸다. 요약이나 조치 박스를 덧붙이지 않는다.
원문의 점검 단계와 설정값, 적용 조건, 안전 주의사항을 유지한다. 작업자가 이해하기 쉽게 핵심부터 쓴다.
"""
DEFAULT_CALLOUT_FORMAT = """위험 여부 판단이나 복잡한 점검 절차를 강조할 때만 Markdown 인용 박스를 쓴다. 첫 줄에 > [!SUMMARY] 제목 또는 > [!ACTION] 제목, 내용의 각 줄 맨 앞에는 > 하나만 붙이고 앞뒤는 한 줄 비운다. 짧은 답변이나 사양 설명은 박스 없이 답한다. 중복 금지."""
CITATION_INSTRUCTIONS = (
    "\nAfter each factual claim supported by the evidence, copy the exact [chunk:n] marker from the "
    "supporting evidence block. If several blocks support the claim, cite each one separately. "
    "Verify the drafts against these blocks. Omit unsupported facts and never invent a marker. "
    "Use only these chunk markers for citations, without branch labels or a separate source list.")
CHUNK_CITATION = re.compile(r"\[chunk:[^\]\r\n]*\]", re.IGNORECASE)
NUMERIC_GROUP = r"(?:\[\d+(?:[ \t]*,[ \t]*\d+)*\][ \t]*)+"
NUMERIC_CITATIONS = re.compile(
    r"(?P<ticks>`+).*?(?P=ticks)"  # Skip inline code, including examples with a following sentence.
    rf"|(?<!\d\.)(?<!No\.)(?<=[.!?。→])[ \t]*{NUMERIC_GROUP}(?=[.!?]?[ \t]*\r?$)"
    # Require a sentence ending so that e.g. "Parameter [1]." stays literal.
    rf"|(?P<before_period>니다|세요|시오|한다|된다|있다|없다|이다)[ \t]*{NUMERIC_GROUP}(?=\.(?:\s|$))",
    re.IGNORECASE)
HEADINGS_VMI = {
    "V": "=== [V] Text chunks (dense search) ===",
    "M": "=== [M] Text and tables on pages retrieved by page image (figures, photos, screens, callouts) ===",
    "I": "=== [I] Knowledge-graph passages and tables ===",
    "D": "=== [D] Other passages that mention the part / item numbers of the question or draft 1 ===",
}

HEADINGS = {
    "A": "=== [A] Knowledge-graph evidence (precise factual relations) ===",
    "B": "=== [B] Tables extracted from the manual ===",
    "C": "=== [C] Text adjacent to retrieved figure pages ===",
    "D": "=== [D] Other passages that mention the part / item numbers of the question or draft 1 ===",
}
HEADING_C_V2 = "=== [C] Text and tables on pages retrieved by page image (figures, photos, screens, callouts) ==="
BRANCHES = {"A": dict(mode="text"), "B": dict(mode="table", seed_type="table")}

SYSTEM_REWRITE = (
    "You turn a machine-tool operator's spoken question into a search query for the machine's manual "
    "(operation / maintenance manual or parts list; it may be printed in English or Korean). Write ONE line: "
    "the item the question is about and the terms the manual would print for it, in English and Korean "
    "(e.g. 볼스크류 -> BALL SCREW 볼스크류, 댐퍼 -> DAMPER, 절전 -> power saving 절전 기능). Keep every alarm "
    "number, part number, parameter number, signal, screen, key and switch name exactly. Drop greetings, "
    "feelings and filler. No explanation.")

# Part / item numbers: >= 6 ASCII characters with a digit and a letter or hyphen (180313-00015, R70173, A02B-0236-K111).
ID_TOKEN = re.compile(r"(?<![A-Za-z0-9_-])(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z-])"
                      r"[A-Za-z0-9][A-Za-z0-9_-]{4,}[A-Za-z0-9](?![A-Za-z0-9_-])")
NUM_CITE = re.compile(r"\s*\[\d+(?:\s*,\s*\d+)*\]")
STRIP_IDX = re.compile(r"^\d+:")     # passage content is "<chunk index>:<text>"


# ---------------------------------------------------------------------- evidence text
def normalize_citations(answer: str, valid_markers: set[str], *, stats: dict | None = None) -> str:
    """Recover numeric citations at sentence or checklist endings. Count recoveries by group."""
    references = set(re.findall(r"(?m)^ {0,3}\[(\d+)\]:", answer))
    counts = dict(numeric_groups=0, numeric_markers=0, recovered_before_period=0, recovered_at_line_end=0)

    def replace_group(match):
        if match["ticks"]:
            return match[0]
        numbers = re.findall(r"\d+", match[0])
        if references.intersection(numbers):
            return match[0]
        counts["numeric_groups"] += 1
        counts["numeric_markers"] += len(numbers)
        if any(f"[chunk:{n}]" not in valid_markers for n in numbers):
            return match[0]
        counts["recovered_before_period" if match["before_period"] else "recovered_at_line_end"] += 1
        separate = re.sub(r"[ \t]*,[ \t]*", "] [", match[0])
        return separate.replace("[", "[chunk:")

    lines = answer.split("\n")
    fence = ""
    for i, line in enumerate(lines):
        code = line.lstrip(" >\t")
        if fence:
            if code.startswith(fence) and not code.rstrip().strip(fence[0]):
                fence = ""
        elif opening := re.match(r"`{3,}|~{3,}", code):
            fence = opening[0]
        elif not line.startswith(("    ", "\t")):
            lines[i] = NUMERIC_CITATIONS.sub(replace_group, line)
    normalized = CHUNK_CITATION.sub(
        lambda m: m[0].lower() if m[0].lower() in valid_markers else "", "\n".join(lines)).strip()
    if stats is not None:
        tags = CHUNK_CITATION.findall(answer)
        valid = sum(tag.lower() in valid_markers for tag in tags)
        invalid = len(tags) - valid
        status = "standard" if valid else "none"
        if counts["numeric_groups"] or invalid:
            status = "nonstandard"
        stats.update(counts, candidates=len(valid_markers), valid_tags_before=valid, invalid_tags_before=invalid,
                     unique_after=len(set(CHUNK_CITATION.findall(normalized))), format=status)
    return normalized


def render(item: dict[str, Any], rank: int) -> str:
    label = f"chunk:{item['citation_index']}" if "citation_index" in item else rank
    if item["type"] == "table":
        t = item["table"]
        if settings.TABLE_ROWS == "records":   # one line per row, each value next to its column name
            head = [str(h).strip() or f"col{j + 1}" for j, h in enumerate(t["header"])]
            rows = ["- " + "; ".join(f"{h}: {str(v).strip()}" for h, v in zip(head, row) if str(v).strip())
                    for row in t["rows"]]
            return (f"[{label}] table {item['id']}\nCaption: {item.get('caption', '')}\n"
                    f"Columns: {' | '.join(head)}\n" + "\n".join(r for r in rows if r != "- "))
        return (f"[{label}] table {item['id']}\nCaption: {item.get('caption', '')}\n"
                f"Headers: {t['header']}\nRows: {t['rows']}")
    text = STRIP_IDX.sub("", item["content"], count=1) if settings.PROMPTS == "v2" else item["content"]
    return f"[{label}] passage {item['id']}\n{text}"   # passages and figure pages


def fit(blocks: list[str], budget: int | None = None) -> list[str]:
    """Trim every block to an equal share when over budget (never drop a whole branch)."""
    budget = settings.SOURCE_CHARS if budget is None else budget
    if not blocks or sum(map(len, blocks)) <= budget:
        return blocks
    share = max(100 if settings.ANSWER_TOKENS else 400, budget // len(blocks))
    return [b if len(b) <= share else b[:share] + f"\n… (잘림, 원본 {len(b)}자)" for b in blocks]


#region 첫번째 초안 생성
def parse_labels(raw: str, labels: str = "ABC") -> dict[str, Any]:
    """Split a fusion answer into display text, citation-free text (for grading), USED labels."""
    # 예시 (labels="VMID"):
    # 볼스크류의 지정 윤활제는 예시 그리스 A입니다. [I]
    # 주입구 위치는 매뉴얼의 그림을 참고하세요. [M]
    
    # USED: I, M

    # m: 정규식 매칭 객체. m.group(0)은 "USED: I, M", m.group(1)은 "I, M".

    # used: 중복을 제거하고 정렬한 라벨 목록 ["I", "M"].

    # display: "볼스크류의 지정 윤활제는 예시 그리스 A입니다. [I]\n"
    #          "주입구 위치는 매뉴얼의 그림을 참고하세요. [M]"

    # clean: "볼스크류의 지정 윤활제는 예시 그리스 A입니다.\n"
    #        "주입구 위치는 매뉴얼의 그림을 참고하세요."

    # 반환할 때 display는 answer, clean은 answer_clean, used는 used_sources에 담긴다.
    # 첫 번째 초안 d1에는 answer_clean이 들어간다.

    L = labels  # V M I (D)

    # 응답에 USED: V, I 같은 줄이 있으면 사용한 경로를 뽑아냄. 중복은 제거하고 정렬
    m = re.search(rf"USED:\s*([{L},\s/and]+)", raw, re.IGNORECASE)
    used = sorted(set(re.findall(rf"[{L}]", m.group(1).upper()))) if m else []

    # USED: 부터 끝까지 떼어내고, 남은 본문을 display에 넣음
    display = re.sub(r"\n*\s*USED:.*$", "", raw, flags=re.IGNORECASE | re.DOTALL).strip()
    # [V], [I] 같은 경로를 표시한 인용을 지워 clean을 만듬
    clean = re.sub(rf"\s*\[(?:{'|'.join(L)})(?:\s*,\s*[{L}])*\]", "", display).strip()
    # USED: 에서 경로를 얻지 못한 경우, 본문에 있는 [V], [I] 같은 단일 라벨을 찾아 사용 경로로 기록
    used = used or sorted(set(re.findall(rf"\[([{L}])\]", display)))

    return {"answer": display, "answer_clean": clean or display, "used_sources": used}

#endregion

# ---------------------------------------------------------------------- generators
class Generator:
    def __init__(self, service, chat: Callable[[str, str], str],
                 multimodal: Callable[[str, int], list] | None = None, scorer=None):
        self.service, self.multimodal, self._chat = service, multimodal, chat
        cache = Path(settings.REWRITE_CACHE) if settings.REWRITE_CACHE else None
        self._rewrites = json.loads(cache.read_text()) if cache and cache.exists() else {}
        note = settings.ANSWER_NOTE
        self.chat = (lambda system, user, **kw: chat(f"{system}\n{note}", user, **kw)) if note else chat
        self.scorer, self._texts, self._known = None, None, None
        if settings.A_POOL or (multimodal is not None and settings.C_SELECT == "rerank") or (scorer and settings.V_POOL):
            from .backend import Scorer
            self.scorer = scorer or Scorer(service.embedder)

    #region search_query 질문재작성
    def search_query(self, question: str, prompt: str | None = None) -> str:
        """
            The question rewritten into the manual's terms (one LLM call per new question, cached).
            1. 이전에 재작성한 질문인지 확인
            2. 새로운 질문이라면 LLM 호출
            3. 재작성 결과를 메모리와 파일에 저장
            4. 재작성된 질문 반환
        """

        # The shared cache is keyed by question alone. Only default rewrites can use it.
        prompt = prompt or SYSTEM_REWRITE
        if prompt != SYSTEM_REWRITE or question not in self._rewrites:
            with timing.stage("Q.rewrite"):
                # LLM을 이용한 질문 재작성
                raw = self._chat(prompt, question, max_tokens=120).strip()

            # LLM 응답결과를 정리 - 밑줄내림 변환, 빈칸인지 체크, 여백제거. 공백이라면 원문 전달
            rewritten = (raw.splitlines() or [""])[0].strip() or question
            if prompt != SYSTEM_REWRITE:
                return rewritten
            self._rewrites[question] = rewritten

            if settings.REWRITE_CACHE:
                # 재생성된 결과를 rewrite.json에 저장
                Path(settings.REWRITE_CACHE).write_text(json.dumps(self._rewrites, ensure_ascii=False, indent=1))

        return self._rewrites[question]
    #endregion

    def _rerank(self, question: str, items: list[dict], top_k: int) -> list[dict]:
        scores = self.scorer(question, [STRIP_IDX.sub("", it["content"], count=1) for it in items])
        order = sorted(range(len(items)), key=lambda i: -scores[i])[:top_k]
        return [dict(items[i], graph_score=items[i]["score"], score=scores[i]) for i in order]

    def answer(self, question: str, mode: str, top_k: int = 5,
               seed_type: str | None = None) -> dict[str, Any]:
        head, _, labels = mode.partition(":")
        if set(labels) & set("VMI"):              # VMI split; old and new labels do not mix
            if set(labels) - set("VMI") or head not in ("fusion", "fusion_draft"):
                raise ValueError(f"mode {mode!r}: use fusion:<V/M/I letters> or fusion_draft:VMI")
            if head == "fusion_draft":
                return self.fusion_draft_vmi(question, top_k, labels)
            return self.fusion_vmi(question, top_k, labels, mode)
        if mode == "fusion" or mode.startswith("fusion:"):
            return self.fusion(question, top_k, mode.partition(":")[2] or "ABC", mode)
        if mode == "fusion_draft":
            return self.fusion_draft(question, top_k)
        return self.single(question, mode, top_k, seed_type)

    def single(self, question: str, mode: str, top_k: int, seed_type: str | None) -> dict:
        items = self.service.search(question, mode, top_k, seed_type)
        blocks = fit([render(it, i) for i, it in enumerate(items, 1)])
        with timing.stage(f"G.{mode}"):
            raw = self.chat(SYSTEM_SINGLE, f"Question: {question}\n\nSources:\n" + "\n\n".join(blocks))
        # No `answer_clean` here: single modes are graded with their [n] citations, as originally.
        return {"question": question, "mode": mode, "seed_type": seed_type,
                "answer": raw, "sources": items}

    def collect(self, question: str, top_k: int, use: str = "ABC") -> dict[str, list[dict]]:
        """Run the branches in `use`; a failing branch contributes nothing instead of failing the answer."""
        calls = {k: (lambda kw=kw: self.service.search(question, top_k=top_k, **kw))
                 for k, kw in BRANCHES.items()}
        if settings.B_REWRITE:                 # [B]: search the table schemas with the question in manual terms
            calls["B"] = lambda: self.service.search(self.search_query(question), top_k=top_k, **BRANCHES["B"])
        if settings.A_POOL > top_k:            # [A]: wider graph search, then keep the top_k most relevant
            def calls_a():
                pool = self.service.search(question, top_k=settings.A_POOL, **BRANCHES["A"])
                if settings.A_REWRITE:         # + the pool of the question in manual terms; rerank on the question
                    seen = {it["id"] for it in pool}
                    pool += [it for it in self.service.search(self.search_query(question), top_k=settings.A_POOL,
                                                              **BRANCHES["A"]) if it["id"] not in seen]
                with timing.stage("A.rerank"):
                    return self._rerank(question, pool, top_k)
            calls["A"] = calls_a
        out = {}
        if self.multimodal is not None:        # runs after [A] so that it can skip chunks [A] already has
            if settings.C_SELECT == "rerank":
                have = lambda: {STRIP_IDX.sub("", it["content"], count=1) for it in out.get("A", [])}  # noqa: E731
                tables = lambda: {it["id"] for it in out.get("B", []) if it["type"] == "table"}      # noqa: E731
                near = lambda: [int(it["content"].split(":", 1)[0]) for it in out.get("A", [])] \
                    if settings.C_NEAR_A else []                                                    # noqa: E731
                calls["C"] = lambda: self.multimodal(question, top_k, exclude=have(), score=self.scorer,
                                                     exclude_tables=tables(), near=near())
            else:
                calls["C"] = lambda: self.multimodal(question, top_k)
        calls = {k: v for k, v in calls.items() if k in use}
        self.failed = []
        for label, call in calls.items():
            try:
                out[label] = call()
            except Exception as exc:                                  # noqa: BLE001
                out[label] = []
                self.failed.append(label)
                print(f"[fusion] branch {label} failed: {type(exc).__name__}: {exc}", flush=True)
        return out

    def id_hop(self, text: str, have: set[str]) -> list[dict]:
        """Passages that mention the rarer part / item numbers in `text` (not in `have`), most specific first.

        Second hop for "where else is this part used" and "what does this number refer to": the numbers come
        from the question and draft 1; numbers found in more than ID_HOP_MAX_DF passages (machine model,
        option codes) are ignored.
        """
        if self._texts is None:
            self._texts = [STRIP_IDX.sub("", str(c), count=1) for c in self.service.passages["content"]]
        ids = list(dict.fromkeys(ID_TOKEN.findall(text)))
        df = {x: sum(x in t for t in self._texts) for x in ids}
        ids = [x for x in ids if 0 < df[x] <= settings.ID_HOP_MAX_DF]
        scored = [(sum(1 / df[x] for x in ids if x in t), i) for i, t in enumerate(self._texts) if t not in have]
        top = sorted((x for x in scored if x[0] > 0), key=lambda x: -x[0])[: settings.ID_HOP]
        return [dict(self.service._passage(i, sc), matched=[x for x in ids if x in self._texts[i]])
                for sc, i in top]

    def unknown_ids(self, answer: str, question: str) -> list[str]:
        """Part / item numbers (with a capital letter or a hyphen) in `answer` that no passage or table prints."""
        if self._known is None:
            if self._texts is None:
                self._texts = [STRIP_IDX.sub("", str(c), count=1) for c in self.service.passages["content"]]
            self._known = "\n".join(self._texts + [f"{t.get('caption', '')} {t['table']}" for t in self.service.tables])
        return [x for x in dict.fromkeys(ID_TOKEN.findall(answer))
                if re.search(r"[A-Z-]", x) and x not in question and x not in self._known]

    def context(self, branches: dict[str, list[dict]]) -> str:
        heads = {**HEADINGS, "C": HEADING_C_V2} if settings.PROMPTS == "v2" else HEADINGS
        parts = [f"{heads[k]}\n" + "\n\n".join(
                     fit([render(it, i) for i, it in enumerate(branches[k], 1)],
                         settings.SOURCE_CHARS // 3))
                 for k in "ABCD" if branches.get(k)]
        return "\n\n".join(parts) if parts else "(no evidence retrieved)"

    def _result(self, question, mode, branches, **fields) -> dict:
        return {"question": question, "mode": mode, "seed_type": None,
                "retrieved": {k: len(v) for k, v in branches.items()}, **fields, **self._failures(),
                "sources": [dict(it, branch=k) for k in "ABCD" for it in branches.get(k) or []]}

    def _failures(self) -> dict:
        """Branches that raised (e.g. CUDA OOM in [C]/[M]) and were answered without; counted in the eval summary."""
        return {"branch_failed": list(self.failed)} if getattr(self, "failed", None) else {}

    def fusion(self, question: str, top_k: int = 5, use: str = "ABC", mode: str = "fusion") -> dict:
        branches = self.collect(question, top_k, use)
        with timing.stage("G.fusion"):
            raw = self.chat(prompts()[0], f"{self.context(branches)}\n\nQuestion: {question}\n\nAnswer:")
        return self._result(question, mode, branches, **parse_labels(raw))

    def fusion_draft(self, question: str, top_k: int = 5) -> dict:
        branches = self.collect(question, top_k)
        ctx = self.context(branches)
        with timing.stage("G.fusion"):
            d1 = parse_labels(self.chat(prompts()[0],
                                        f"{ctx}\n\nQuestion: {question}\n\nAnswer:").strip())["answer_clean"]
        try:
            d2 = NUM_CITE.sub("", self.single(question, "integrated", top_k, "text")["answer"]).strip()
        except Exception as exc:                                      # noqa: BLE001
            d2 = ""
            self.failed.append("draft2")
            print(f"[fusion_draft] draft 2 failed: {type(exc).__name__}: {exc}", flush=True)
        if settings.ID_HOP:
            with timing.stage("G.hop"):
                have = {STRIP_IDX.sub("", it["content"], count=1) for k in "AC" for it in branches.get(k) or []}
                have |= {it["content"].split(") ", 1)[-1] for it in branches.get("C") or []}
                hop = self.id_hop(f"{question}\n{d1}", have)
            if hop:
                branches = {**branches, "D": hop}
                ctx = self.context(branches)
        with timing.stage("G.final"):
            final = self.chat(prompts()[1], f"{ctx}\n\nQuestion: {question}\n\n"
                                            f"=== Draft 1 ===\n{d1}\n\n=== Draft 2 ===\n{d2 or '(none)'}"
                                            f"\n\nFinal answer:").strip()
        if settings.ID_CHECK:
            bad = self.unknown_ids(final, question)
            if bad:                  # a part / item number printed nowhere in the manual: answer again, once
                with timing.stage("G.recheck"):
                    final = self.chat(prompts()[1], f"{ctx}\n\nQuestion: {question}\n\n"
                                                    f"=== Draft 1 ===\n{d1}\n\n=== Draft 2 ===\n{d2 or '(none)'}"
                                                    f"\n\nNote: a previous final answer gave {', '.join(bad)}, which the "
                                                    f"manual does not contain. Use only numbers printed in the "
                                                    f"evidence.\n\nFinal answer:").strip()
        clean = re.sub(r"\s*\[(?:[A-D]|\d+)(?:\s*,\s*(?:[A-D]|\d+))*\]", "", final).strip()
        return self._result(question, "fusion_draft", branches, answer=final,
                            answer_clean=clean or final, used_sources=[],
                            drafts={"fusion": d1, "integrated": d2})

    # ------------------------------------------------------------------ VMI split
    def _vmi_scorer(self):
        if self.scorer is None and (settings.V_POOL or settings.A_POOL):
            from .backend import Scorer
            self.scorer = Scorer(self.service.embedder)
        return self.scorer

    #region V 검색
    # V 검색의 문단 후보를 가져오고, I에서 나온 문단과 겹치는 후보를 줄인 뒤, 상위 top_k개를 반환
    def _vanilla(self, question: str, top_k: int, skip: set[str]) -> list[dict]:
        # 질문과 문단의 벡터 유사도를 기준으로 후보를 가져와 pool에 적재 / max(20,5) + if(중복 3) = 23 / 후보를 최대 23개 찾아달라 요청
        pool = self.service.dense(question, max(settings.V_POOL, top_k) + len(skip))
        # 각 후보의 앞쪽 청크번호를 떼고, 남은 본문이 중복문단(skip)이라면 제외
        pool = [it for it in pool if STRIP_IDX.sub("", it["content"], count=1) not in skip] or pool

        # V_POOL이 0이 아니고 스코어함수가 있다면 재정렬 분기
        if settings.V_POOL and self._vmi_scorer():
            with timing.stage("V.rerank"):
                # rerank 과정을 통해 상위 top_k개를 반환
                return self._rerank(question, pool, top_k)

        # 벡터검색 순서대로 top_k개를 반환 (이미 유사도 점수가 높은 순서)
        return pool[:top_k]

    #endregion

    #region I 검색
    def _integrated(self, question: str, top_k: int, rewrite_prompt=None) -> list[dict]:
        fact_sources = {}
        hits = self._integrated_hits(question, top_k, fact_sources, rewrite_prompt)
        for hit in hits:
            if hit["type"] == "passage":
                hit["i_relations"] = [list(fact) for fact, sources in fact_sources.items() if hit["id"] in sources]
        return hits

    def _integrated_hits(self, question: str, top_k: int, fact_sources: dict, rewrite_prompt=None) -> list[dict]:
        """[I]: knowledge-graph passages (cross-encoder) then tables (graph order, never cross-encoded)."""
        # In order mode the passage pool is discarded. Only the integrated seed supplies evidence.
        text_sources = None if settings.I_MERGE == "order" else fact_sources

        # 원래 질문으로 문단후보를 검색해 pool에 적재. BRANCHES[A] → mode = text
        # self.service.search : search.py → search() → mode = "text" → _search_text()
        # pool = 검색 결과 리스트
        pool = self.service.search(question, top_k=max(settings.A_POOL, top_k), fact_sources=text_sources, **BRANCHES["A"])

        # 재작성에 쓰기 위해 chunk id를 기억하기 위한 변수
        seen = {it["id"] for it in pool}

        # 사용자의 질문을 매뉴얼에서 사용되는 표현에 맞게 재작성하여 추가로 검색
        # 예 ) 원본질문 : "이 장비는 몇 도에서 사용할 수 있어?"
        #   재작성결과  : "장비 설치 환경의 허용 주위 온도 및 운전 온도 범위"
        rewritten = None
        if settings.A_REWRITE:
            rewritten = self.search_query(question, rewrite_prompt)
            # 기존 seen에 없는 문단만 pool에 추가하고 seen을 갱신
            pool += [
                it 
                # 질문 재작성을 통한 검색 후보(중복 제외)를 pool에 추가 적재
                for it in self.service.search(
                    rewritten,
                    top_k=max(settings.A_POOL, top_k),
                    fact_sources=text_sources, 
                    **BRANCHES["A"]
                ) 
                if it["id"] not in seen
            ]

            seen = {it["id"] for it in pool}

        # ip : 문단 후보 / it_ : 표 후보
        # 문단과 표가 함께 연결된 그래프를 검색
        ip, it_ = (self.service.integrated_split(question, settings.I_PPR_POOL, settings.I_PPR_POOL, fact_sources=fact_sources)
                   if settings.I_MERGE in ("union", "rrf", "order") else ([], []))

        # I_MERGE가 order라면 ip + it_ 를 하나의 점수 순서로 정렬해 반환 / 문단과 표가 섞일 수 있음
        if settings.I_MERGE == "order":           # one integrated-PPR list (reference)
            mixed = sorted(ip + it_, key=lambda x: -x["score"])
            return mixed[:top_k + settings.I_TABLES]
        # union, rrf 라면 통합 그래프가 찾은 문단 ip 중 새 문단을 pool에 추가
        if settings.I_MERGE in ("union", "rrf"):
            pool += [x for x in ip if x["id"] not in seen]

        # 원래 질문을 기준으로 문단 후보를 다시 채점하고 상위 top_k개를 passages에 보관
        if self.scorer:
            with timing.stage("I.rerank"):
                passages = self._rerank(question, pool, top_k)
        else:
            passages = pool[:top_k]

        # bq : 표 검색에 쓸 질문
        # B_REWRITE가 켜져있으면 재작성된 질문을 사용
        bq = (rewritten or self.search_query(question, rewrite_prompt)) if settings.B_REWRITE else question
        # bq로 표 후보를 검색해 b에 적재. BRANCHES[B] → mode = table
        b = self.service.search(bq, top_k=max(settings.I_PPR_POOL, settings.I_TABLES), **BRANCHES["B"])

        # I_MERGE가 rrf라면 b와 it_의 순위를 합침. 합산 점수가 높은 표를 I_TABLES 숫자만큼 고름
        if settings.I_MERGE == "rrf":            # tables: reciprocal-rank fusion of [B] order and integrated order
            r = {}
            for lst in (b, it_):
                for k, x in enumerate(lst):
                    r.setdefault(x["id"], [x, 0.0])[1] += 1.0 / (60 + k + 1)
            tables = [x for x, _ in sorted(r.values(), key=lambda v: -v[1])][: settings.I_TABLES]
        else:
            tables = b[: settings.I_TABLES]

        # passages와 tables를 이어붙임.
        # passages = [문단1, 문단2] tables = [표1] → [문단1, 문단2, 표1]
        return passages + tables

    #endregion

    #region collect_vmi
    # i-v-m 의 순서로 검색을 호출, 결과는 v-m-i 순서로 돌려줌. i를 먼저 실행하기에 v와 m이 i에서 이미 찾은 자료를 참고 가능함
    def collect_vmi(self, question: str, top_k: int, use: str = "VMI", *, emit=None,
                    rewrite_prompt=None) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {} # out[I], out[V], out[M]
        self._vmi_scorer()  # 후보의 순위를 다시 매길 점수 함수 준비
        self.failed = []    # 질문에서 실패한 검색 경로를 기록함

        def run(label, fn):
            try:
                out[label] = fn()
            except GPUInferenceError:
                raise
            except Exception as exc:                                  # noqa: BLE001
                out[label] = []
                self.failed.append(label)
                print(f"[vmi] branch {label} failed: {type(exc).__name__}: {exc}", flush=True)

        # kv : V가 넘길 문단 수 / ki : I가 넘길 문단 수
        kv, ki = settings.V_K or top_k, settings.I_K or top_k

        # I 검색 실행
        if "I" in use:
            _progress(emit, "integrated_search", "문서의 관계와 표에서 근거를 검색하는 중")
            run("I", lambda: self._integrated(question, ki, rewrite_prompt)) # 반환한 문단과 표를 out["I"] 에 적재
        # 본문 집합 생성
        texts = lambda k: {STRIP_IDX.sub("", it["content"], count=1)                         # noqa: E731
                           for it in out.get(k, []) if it["type"] == "passage"}

        # V 검색 실행
        if "V" in use:
            _progress(emit, "text_search", "관련 문장을 검색하는 중")
            # V_EXCLUDE는 I에서 찾은 문단을 _vanilla에 넘겨 중복을 줄임
            run("V", lambda: self._vanilla(question, kv, texts("I") if settings.V_EXCLUDE else set()))

        # M 검색 준비
        if "M" in use and self.multimodal is not None:
            _progress(emit, "page_search", "페이지 이미지에서 관련 근거를 찾는 중")
            # M에서 중복 후보를 걸러낼 때 사용
            have = texts("I") | texts("V") # have에 I, V 문단을 적재
            tabs = {it["id"] for it in out.get("I", []) if it["type"] == "table"} # tabs에 I의 표 ID를 적재

            # I 문단이 실린 페이지를 후보에 추가
            near = [int(it["content"].split(":", 1)[0]) for it in out.get("I", [])
                    if it["type"] == "passage"] if settings.M_NEAR else []

            # M 검색에 have, tabs, near, 점수함수를 넘기고 M에서 중복후보를 걸러내고 질문과 관련 높은 근거를 재선택
            if settings.C_SELECT == "rerank":
                # multimodal.py → MultimodalBranch.search()
                run("M", lambda: self.multimodal(question, top_k, exclude=have, score=self.scorer,
                                                 exclude_tables=tabs, near=near))
            else:
                run("M", lambda: self.multimodal(question, top_k))
        # 결과를 V, M, I 순으로 반환
        return {k: out[k] for k in "VMI" if k in out}

    #endregion

    #region Context_VMI
    # I,V,M 의 검색결과를 어떤형태로 LLM에 전달되는지 보여주는 함수
    # 경로별 가중치로 텍스트 분량을 배분.   V:M:I = 1:1:2, + D:1 
    # 기본 SOURCE_CHARS = 24000자
    def context_vmi(self, branches: dict[str, list[dict]], budget=None) -> str:
        budget = settings.SOURCE_CHARS if budget is None else budget
        w = dict(zip("VMI", (float(x) for x in settings.VMI_WEIGHTS.split(","))), D=1.0)
        total = sum(w[k] for k in branches if branches.get(k)) or 1.0
        parts = [f"{HEADINGS_VMI[k]}\n" + "\n\n".join(
                     fit([render(it, i) for i, it in enumerate(branches[k], 1)],
                         int(budget * w[k] / total)))
                 for k in "VMID" if branches.get(k)]
        return "\n\n".join(parts) if parts else "(no evidence retrieved)"

    #endregion
    def _result_vmi(self, question, mode, branches, **fields) -> dict:
        return {"question": question, "mode": mode, "seed_type": None,
                "retrieved": {k: len(v) for k, v in branches.items()}, **fields, **self._failures(),
                "sources": [dict(it, branch=k) for k in "VMID" for it in branches.get(k) or []]}

    def fusion_vmi(self, question: str, top_k: int = 5, use: str = "VMI", mode: str = "fusion:VMI") -> dict:
        branches = self.collect_vmi(question, top_k, use)
        with timing.stage("G.fusion"):
            raw = self.chat(SYSTEM_FUSION_V3, f"{self.context_vmi(branches)}\n\nQuestion: {question}\n\nAnswer:")
        return self._result_vmi(question, mode, branches, **parse_labels(raw, "VMID"))

    def _fit_prompt(self, system, build, budget):
        # Rebuild only the evidence. Count the question, drafts and chat template each time.
        previous = None
        while True:
            prompt = build(budget)
            if not settings.ANSWER_TOKENS:
                return prompt, budget
            if prompt != previous:
                count, window = self._chat.token_count(system, prompt)
                if count + settings.ANSWER_TOKENS <= window:
                    return prompt, budget
                previous = prompt
            if budget <= 100:
                raise GPUInferenceError("질문과 초안이 모델의 입력 한도를 초과했습니다. 질문 범위를 좁혀 주세요.")
            budget = budget * 3 // 4

    def _vmi_answer(self, system, build, emit=None):
        if settings.ANSWER_NOTE:
            system = f"{system}\n{settings.ANSWER_NOTE}"
        budget = settings.SOURCE_CHARS
        shortened = False
        repeats = 0
        for attempt in range(3):
            prompt, budget = self._fit_prompt(system, build, budget)
            try:
                options = {"repetition_penalty": (1.05, 1.10)[repeats - 1]} if repeats else {}
                return self._final_vmi(prompt, emit, system, **options)
            except RepeatedAnswer:
                if attempt == 2:
                    raise
                if not repeats:
                    system += RETRY_RULE
                repeats += 1
                notice = "답변이 반복되어 다시 생성하고 있습니다."
            except OutputLimit:
                if shortened or attempt == 2:
                    raise
                shortened = True
                budget //= 2
                system += "\nAnswer concisely, grouping related facts and avoiding repetition."
                notice = "길이 제한으로 근거를 줄여 다시 작성하는 중"
            if emit is not None:
                emit("replace", "")
                _progress(emit, "revise", notice)

    def _final_vmi(self, prompt, emit, system, **options):
        # Only the retrieved sources can justify consecutive bits, never the drafts.
        evidence = prompt.partition("\n\n=== Draft 1 ===")[0]
        if evidence.startswith("Question:"):
            evidence = evidence.partition("\n\nSources:\n")[2]
        else:
            evidence = evidence.partition("\n\nQuestion:")[0]
        # Only the final answer streams to the user. Both drafts keep the original checks.
        detector = RepetitionDetector(evidence, check_relists=emit is not None)
        if emit is None:
            answer = self._chat(system, prompt, **options).strip()
            if detector.feed(answer + "\n"):
                raise RepeatedAnswer()
            return answer
        chunks = []
        from contextlib import closing
        with closing(self._chat.stream(system, prompt, **options)) as stream:
            for token in stream:
                if detector.feed(token):
                    raise RepeatedAnswer()
                chunks.append(token)
                emit("token", token)
        if detector.feed("\n"):
            raise RepeatedAnswer()
        return "".join(chunks).strip()

    #region Fusion_draft_VMI
    def fusion_draft_vmi(self, question: str, top_k: int = 5, use: str = "VMI", *, emit=None,
                         prepare_citations=None, answer_format="", threeway_rules=None) -> dict:
        rules = threeway_rules or {}
        # cllect_vmi 로 자료를 검색, 경로별 결과를 branchs에 적재.
        branches = self.collect_vmi(question, top_k, use, emit=emit, rewrite_prompt=rules.get("rewrite"))

        # 스트리밍 중이고, self.failed에 실패한 검색경로가 있으면, 빈 answer와 실패 정보가 담긴 결과를 반환하여 오류처리
        if emit is not None and self.failed:
            return self._result_vmi(question, f"fusion_draft:{use}", branches, answer="")

        # 검색결과를 프롬프트에 넣을 문자열 ctx로 변환. [V], [M], [I] 섹션을 만들고, 설정된 분량에 맞춰 근거 텍스트를 정리
        _progress(emit, "draft", "검색한 근거로 답변 초안을 작성하는 중")
        # d1 : 첫번째 초안 / d2 : 두번째 초안
        # 첫번째 초안을 만드는데 걸리는 시간을 측정. timing.stage()는 시간을 재는 코드
        with timing.stage("G.fusion"):
            draft = self._vmi_answer(rules.get("draft1", SYSTEM_FUSION_V3), lambda budget:
                f"{self.context_vmi(branches, budget)}\n\nQuestion: {question}\n\nAnswer:")
            d1 = parse_labels(draft, "VMID")["answer_clean"]
        
        d2 = ""
        # [I]에 검색결과가 있을 때만 두번 째 초안을 작성
        if branches.get("I"):                     
            blocks = [render(it, i) for i, it in enumerate(branches["I"], 1)]
            with timing.stage("G.integrated"):
                raw = self._vmi_answer(rules.get("draft2", SYSTEM_SINGLE), lambda budget:
                    f"Question: {question}\n\nSources:\n" + "\n\n".join(fit(blocks, budget)))
            d2 = NUM_CITE.sub("", raw).strip()
        # ID_HOP 설정이 켜져 있으면 부품/항목 번호로 추가 검색을 시작하고 걸린시간을 측정
        if settings.ID_HOP:
            _progress(emit, "extra_search", "부품과 항목 번호의 추가 근거를 찾는 중")
            with timing.stage("G.hop"):
                have = {STRIP_IDX.sub("", it["content"], count=1) for k in "VI" for it in branches.get(k) or []
                        if it["type"] == "passage"}
                have |= {it["content"].split(") ", 1)[-1] for it in branches.get("M") or []}
                # 질문과 d1에 나온 부품/항목 번호를 뽑아 그 번호를 언급하는 다른 문단을 찾음. have에 있는 텍스트는 추가 검색 후보에서 제외
                hop = self.id_hop(f"{question}\n{d1}", have)
            # 추가 근거가 있다면 [D]라는 새 브랜치로 최종 답변 프롬프트에 포함한다.
            if hop:
                branches = {**branches, "D": hop}

        system = rules.get("synth", SYSTEM_SYNTH_V3)
        answer_format = rules.get("answer_format", ANSWER_FORMAT_V3 + (answer_format or DEFAULT_CALLOUT_FORMAT)) + "\n"
        evidence = branches
        if prepare_citations is not None:
            _progress(emit, "citations", "인용할 문서와 페이지를 연결하는 중")
            evidence = prepare_citations(branches)
            valid_markers = {f"[chunk:{item['citation_index']}]" for hits in evidence.values() for item in hits}
            system += CITATION_INSTRUCTIONS
            answer_format += "각 설명 뒤에 근거의 [chunk:숫자] 표기를 그대로 복사한다. 예: [chunk:1]. [1]이나 [1, 5] 형태로 줄이지 않는다.\n"

        # ctx, 질문, 초안1, 초안2를 합쳐 최종 답변용 프롬프트를 생성
        _progress(emit, "final_answer", "최종 답변을 작성하는 중")
        def final_prompt(budget, note=""):
            ctx = self.context_vmi(evidence, budget)
            return (f"{ctx}\n\nQuestion: {question}\n\n=== Draft 1 ===\n{d1}\n\n=== Draft 2 ===\n"
                    f"{d2 or '(none)'}{note}\n\n{answer_format}Final answer:")

        with timing.stage("G.final"):
            # 최종 답변생성 final_vmi를 호출. 토큰을 모은 전체 문자열을 final에 적재
            final = self._vmi_answer(system, final_prompt, emit)
        
        # 최종답변 검사
        if settings.ID_CHECK:
            _progress(emit, "review", "답변에 나온 부품과 항목 번호를 확인하는 중")
            # 질문, 매뉴얼의 문단/표 에서도 찾을 수 없는 부품/항목 번호가 있으면 bad에 적재
            bad = self.unknown_ids(final, question)
            if bad:
                _progress(emit, "revise", "확인된 근거를 바탕으로 답변을 고치는 중")
                with timing.stage("G.recheck"):
                    # 잘못된 답변을 비워줌
                    if emit is not None:
                        emit("replace", "")

                    # 기존 프롬프트에 문제가 된 번호와 "근거에 나온 번호만 사용하라"는 지시를 덧붙여 _final_vmi()를 한번 더 호출하여 결과 재생성
                    note = (f"\n\nNote: a previous final answer gave {', '.join(bad)}, "
                            "which the manual does not contain. Use only numbers printed in the evidence.")
                    final = self._vmi_answer(system, lambda budget: final_prompt(budget, note), emit)
        citation_stats = {}
        if prepare_citations is not None:
            final = normalize_citations(final, valid_markers, stats=citation_stats)
        # 정규식으로 final에서 [V], [D], [1,2] 같은 인용 표기를 제거함
        clean = re.sub(r"\s*\[(?:[A-DVMI]|\d+)(?:\s*,\s*(?:[A-DVMI]|\d+))*\]", "", final).strip()
        if prepare_citations is not None:
            clean = CHUNK_CITATION.sub("", clean).strip()

        # _result_vmi로 최종결과를 조립해 반환
        return self._result_vmi(question, f"fusion_draft:{use}", branches, answer=final,
                                citation_stats=citation_stats,
                                answer_clean=clean or final, used_sources=[], drafts={"fusion": d1, "integrated": d2})

    #endregion
