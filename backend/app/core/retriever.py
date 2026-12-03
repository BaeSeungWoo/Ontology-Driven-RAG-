from abc import ABC, abstractmethod
from dataclasses import dataclass, field, replace
from typing import Any
from pathlib import Path

import re
import pickle

import chromadb
import faiss
import pandas as pd
import numpy as np
import torch

from app.embeddings import load_embeddings, ColpaliEmbedder
from app.factories.config import Config
from app.core.bm25_tokenizer import tokenize_for_bm25
from app.core.ladder_linker import LadderLinker
from app.core.manual_query import PARAMETER_TERM

from pipeline.ingestion.kg_utils import match_entities, expand_bfs

@dataclass
class RetrievalItem:
    id: str
    text: str
    score: float | None
    metadata: dict[str, Any] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)

@dataclass
class RetrievalResult:
    items: list[RetrievalItem]
    context: str = ""

def _content_key(document: str) -> str:
    return re.sub(r"\s+", " ", document).strip().lower()


def _manual_section_name(metadata):
    return (metadata.get("section_title") or "").rsplit(">", 1)[-1].strip().casefold()


CONTENTS_SECTIONS = {"목차", "차례", "contents", "table of contents"}
INDEX_SECTIONS = {"색인", "index"}


def _manual_topic_words(text):
    text = re.sub(r"서보\s*(?:모터)?|\bservo\s+motors?\b", " servo ", text, flags=re.I)
    text = PARAMETER_TERM.sub(" ", text)
    return set(tokenize_for_bm25(text)) - {
        "관련", "설정", "알려줘", "알려", "설명해줘", "설명해", "주세요", "방법", "어떻게",
        "매뉴얼", "매뉴얼에서", "설명서", "절차", "what", "is", "how", "to", "a", "the",
    }


def _manual_section_from_contents(pdf, topic, contents=None):
    outline = pdf.get_toc()
    compact_contents = re.sub(r"\s+", "", contents or "").casefold()
    matches = []
    for index, (level, title, page) in enumerate(outline):
        title = title.strip()
        section = re.match(r"\d+(?:\.\d+)+", title)
        title_words = _manual_topic_words(title[section.end():] if section else title)
        overlap = topic & title_words
        if not 1 <= page <= len(pdf) or not overlap:
            continue
        if contents is None and overlap != topic:
            continue
        compact_title = re.sub(r"\s+", "", title).casefold()
        listed = contents is None or (re.search(rf"(?<![\d.]){re.escape(section[0])}(?![\d.])", contents) if section
                  else compact_title and compact_title in compact_contents)
        if listed:
            end, next_title = next(((start, adjacent) for depth, adjacent, start in outline[index + 1:]
                                    if depth <= level and page <= start <= len(pdf)), (len(pdf) + 1, ""))
            score = (len(overlap), len(overlap) / len(title_words) if contents is None else 0)
            matches.append((score, page, end, title, section[0] if section else "", next_title))
    if matches:
        return max(matches, key=lambda match: (match[0], -match[1]))[1:]
    return None


def _search_manual_section(pdf, topic, target, *, from_bookmark=False):
    first, end, title, section, next_title = target
    opening = pdf[first - 1].get_text(sort=True)
    title_words = _manual_topic_words(title.removeprefix(section))
    heading = next((line for line in opening.splitlines() if (
        re.match(rf"\s*{re.escape(section)}\s+\S", line)
        and _manual_topic_words(line.lstrip().removeprefix(section)) & title_words
        if section else _content_key(line) == _content_key(title)
    )), None)
    if not heading and section and from_bookmark:
        # Some PDF text layers put the section number after part of the title.
        section_number = rf"(?<![\d.]){re.escape(section)}(?![\d.])"
        heading = next((line for line in opening.splitlines()
                        if re.search(section_number, line) and _manual_topic_words(line) & title_words), None)
    if not heading:
        return None
    opening = opening.split(heading, 1)[1].lstrip()
    if end == first:
        boundary = next((line for line in opening.splitlines() if _content_key(line) == _content_key(next_title)), None)
        if boundary is None:
            return None
        opening = opening.split(boundary, 1)[0].rstrip()
    pages = [(page, opening if page == first else pdf[page - 1].get_text(sort=True).strip())
             for page in range(first, max(first + 1, end))]
    # A window keeps adjacent definitions and conditions together, while the
    # question's matching terms determine which part of the section to read.
    matches = [topic & _manual_topic_words(body) for _, body in pages]
    windows = [i for i, (_, body) in enumerate(pages) if body]
    if not windows:
        return None
    # A bookmark identifies the whole section. Prefer pages with relevant
    # parameter definitions over pages that only mention the same terms.
    definitions = [
        sum(any(word in label.casefold() for word in topic) for label in
            re.findall(r"(?m)^[ \t]*\d{3,}[ \t]{2,}(\S[^\n]*)", body))
        for _, body in pages
    ] if from_bookmark else [0] * len(pages)
    start = max(windows, key=lambda i: (sum(definitions[i:i + 3]), len(set().union(*matches[i:i + 3])), len(matches[i])))
    selected = [(page, body) for page, body in pages[start:start + 3] if body]
    text = "\n\n".join(f"[PDF {page}쪽]\n{body}" for page, body in selected if body)
    return selected[0][0], selected[-1][0], text


def _resolve_contents(items, query, config, machine):
    from app.core.document_action import catalog_for, pdf_path
    from app.factories.machines import DATA_ROOT
    from pipeline.ingestion.prepared_documents import document_key
    import pymupdf

    topic = _manual_topic_words(query)
    catalog = catalog_for(machine)
    documents = {}
    for item in items:
        if _manual_section_name(item.metadata) in CONTENTS_SECTIONS:
            source = item.metadata.get("source_doc_name")
            if source:
                documents.setdefault(source, []).append(item)
    for source, candidates in documents.items():
        names = [name for name in catalog if document_key(name) == document_key(source)]
        path = pdf_path(names[0], DATA_ROOT, config.id, catalog) if len(names) == 1 else None
        if path is None:
            continue
        try:
            with pymupdf.open(path) as pdf:
                visited = set()
                for item in candidates:
                    target = _manual_section_from_contents(pdf, topic, item.text)
                    if target is None or target in visited:
                        continue
                    visited.add(target)
                    result = _search_manual_section(pdf, topic, target)
                    if result is None:
                        continue
                    first, last, item.text = result
                    item.metadata = {**item.metadata, "section_title": target[2], "page_range": f"{first}-{last}",
                                     "container_type": "texts", "asset_path": "", "context_scope": "pdf_page"}
                    item.extra["contents_section"] = target[3]
        except (OSError, RuntimeError, ValueError, pymupdf.FileDataError):
            # A missing or unreadable PDF must leave ordinary search usable.
            continue
    return [item for item in items if _manual_section_name(item.metadata) not in CONTENTS_SECTIONS | INDEX_SECTIONS]


def _manual_bookmark_hits(topic, config, machine, filenames, *, parameter=False, controller_only=False):
    from app.core.document_action import catalog_for, pdf_path
    from app.factories.machines import DATA_ROOT
    import pymupdf

    catalog = catalog_for(machine)
    if not filenames and not parameter:
        filenames = catalog
    hits = []
    allowed_groups = {"controller"} if controller_only else {"controller", "manual"}
    for filename in filenames:
        group = catalog.get(filename)
        if group not in allowed_groups:
            continue
        path = pdf_path(filename, DATA_ROOT, config.id, catalog)
        if path is None:
            continue
        try:
            with pymupdf.open(path) as pdf:
                target = _manual_section_from_contents(pdf, topic)
                result = _search_manual_section(pdf, topic, target, from_bookmark=True) if target else None
        except (OSError, RuntimeError, ValueError, pymupdf.FileDataError):
            continue
        if not result:
            continue
        first, last, body = result
        body_words = _manual_topic_words(re.sub(r"(?m)^\[PDF \d+쪽\]$", "", body))
        if not topic & body_words:
            continue
        scope = "컨트롤러 파라미터" if parameter else "컨트롤러" if group == "controller" else "장비"
        hits.append(RetrievalItem(
            id=f"bookmark:{path.stem}:{target[3] or first}",
            text=body,
            score=None,
            metadata={"source_doc_name": path.stem, "section_title": target[2],
                      "page_range": f"{first}-{last}", "container_type": "texts",
                      "asset_path": "", "context_scope": "pdf_page"},
            extra={"manual_scope": scope, "bookmark_section": target[3]},
        ))
        if not parameter:
            break
    return hits


def _focus_parameter_range(items, query):
    ranges = set(re.findall(r"(?:파라미터|파라메[터타]|매개변수|parameters?)\s*(?:No\.?\s*)?(\d+)\s*[~～–-]\s*(\d+)", query, re.I))
    if len(ranges) != 1:
        return items
    first, last = map(int, ranges.pop())
    if last < first:
        return items
    focused = []
    has_definition = False
    for item in items:
        if item.metadata.get("context_scope") == "pdf_page":
            sections = []
            for page, body in re.findall(r"\[PDF (\d+)쪽\]\n(.*?)(?=\n\n\[PDF |\Z)", item.text, re.S):
                headings = list(re.finditer(r"(?m)^[ \t]*(\d+)[ \t]{2,}\S", body))
                for i, heading in enumerate(headings):
                    if int(heading[1]) != first:
                        continue
                    end = i + last - first + 1
                    # Require both the full run of headings and the next entry boundary.
                    if end >= len(headings) or any(int(h[1]) != first + j for j, h in enumerate(headings[i:end])):
                        continue
                    sections.append(f"[PDF {page}쪽]\n{body[heading.start():headings[end].start()].strip()}")
            if sections:
                focused.append(replace(item, text="\n\n".join(sections)))
                has_definition = True
                continue
        if re.search(rf"(?<!\d){first}\s*[~～–-]\s*{last}(?!\d)", item.text):
            focused.append(item)
    return focused if has_definition else items

def _deduplicate_items(items: list[RetrievalItem], top_k: int) -> list[RetrievalItem]:
    selected = []
    seen = set()

    for item in items:
        key = _content_key(item.text or "")
        if key in seen:
            continue

        seen.add(key)
        selected.append(item)

        if len(selected) >= top_k:
            break

    return selected

class BaseRetriever(ABC):
    def __init__(self, config: Config):
        self.config = config
        self.embedding_fn = load_embeddings(self.config)

    @abstractmethod
    def search(self, query: str, top_k: int = 5, machine_code: str = "ALL", **kwargs) -> RetrievalResult:
        pass    

    def _load_bm25(self):
        bm25_path = Path(self.config.vector_db.get_search_path("bm25")) / "bm25_bundle.pkl"
        if not bm25_path.exists():
            raise FileNotFoundError(f"BM25 bundle not found: {bm25_path}")
        with bm25_path.open("rb") as f:
            return pickle.load(f)

    def _bm25_bundle(self, machine_code):
        if getattr(self, "machine_search", None) is not None:
            return self.machine_search.bm25(machine_code)
        return self.bm25

    def _bm25_search(self, query: str, machine_code: str, top_k: int, filenames=()) -> list[dict]:
        bundle = self.machine_search.bm25(machine_code, filenames) if filenames else self._bm25_bundle(machine_code)
        if bundle is None:
            return []

        scores = bundle["bm25"].get_scores(tokenize_for_bm25(query))
        order = np.argsort(-scores)
        items: list[dict] = []

        for index in order:
            index = int(index)
            meta = bundle["metadatas"][index] or {}
            if machine_code != "ALL" and not self._matches_machine(meta, machine_code):
                continue

            items.append({
                "id": bundle["ids"][index],
                "document": bundle["documents"][index],
                "metadata": meta,
                "distance": None,
                "similarity": None,
                "bm25_score": float(scores[index]),
                "vector_rank": None,
                "bm25_rank": len(items) + 1,
            })

            if len(items) >= top_k:
                break

        return items

    def _matches_machine(self, meta: dict, machine_code: str) -> bool:
        target = machine_code.strip()
        value = meta.get("machine_code")

        if value is None:
            return False

        if isinstance(value, str):
            return target in value

        if isinstance(value, (list, tuple, set)):
            return any(target == str(v).strip() for v in value if v is not None)

        if isinstance(value, np.ndarray):
            return any(target == str(v).strip() for v in value.tolist() if v is not None)

        return target in str(value)

    def _rrf_merge(self, vector_items: list[dict], bm25_items: list[dict], rrf_k: int = 60) -> list[dict]:
        merged: dict[str, dict] = {}

        for source_name, items in (("vector", vector_items), ("bm25", bm25_items)):
            for rank, item in enumerate(items, start=1):
                chunk_id = item["id"]
                if chunk_id not in merged:
                    merged[chunk_id] = {**item, "rrf_score": 0.0}

                merged[chunk_id]["rrf_score"] += 1.0 / (rrf_k + rank)
                merged[chunk_id][f"{source_name}_rank"] = rank

                if source_name == "vector":
                    merged[chunk_id]["distance"] = item.get("distance")
                    merged[chunk_id]["similarity"] = item.get("similarity")
                else:
                    merged[chunk_id]["bm25_score"] = item.get("bm25_score")

        return sorted(
            merged.values(),
            key=lambda item: item["rrf_score"],
            reverse=True,
        )

    def _load_chunks_df(self) -> pd.DataFrame:
        chunks_path = Path(self.config.vector_db.get_search_path("faiss")) / "chunks.parquet"
        if not chunks_path.exists():
            raise FileNotFoundError(f"Chunks parquet not found: {chunks_path}")
        return pd.read_parquet(chunks_path)

    def _to_json_safe(self, value: Any) -> Any:
        if isinstance(value, str) and self.config.id == "yunam_origin":
            from app.core.ocr_page_context import origin_asset_path
            return origin_asset_path(value, self.config.id)
        if isinstance(value, dict):
            return {str(k): self._to_json_safe(v) for k, v in value.items()}

        if isinstance(value, list):
            return [self._to_json_safe(v) for v in value]

        if isinstance(value, tuple):
            return [self._to_json_safe(v) for v in value]

        if isinstance(value, set):
            return [self._to_json_safe(v) for v in value]

        if isinstance(value, np.ndarray):
            return [self._to_json_safe(v) for v in value.tolist()]

        if isinstance(value, np.integer):
            return int(value)

        if isinstance(value, np.floating):
            return float(value)

        if isinstance(value, np.bool_):
            return bool(value)

        return value

    def _with_page_figures(self, items: list[RetrievalItem], machine_code: str, query: str = "") -> list[RetrievalItem]:
        """Restore OCR page context; offer legacy figures as separate evidence."""
        from app.core.ocr_page_context import expand_paddle_pages
        items = expand_paddle_pages(items, Path(__file__).resolve().parents[3] / "pipeline/data", self.config.id)
        collection = getattr(self, "collection", None)
        if collection is None:
            return items
        figures = []
        seen_paths = {item.metadata.get("asset_path") for item in items}
        visited = set()
        for item in items:
            meta = item.metadata
            if meta.get("context_scope") == "ocr_page":
                continue
            if meta.get("container_type") != "texts":
                continue
            source = meta.get("source_doc_name")
            page = re.fullmatch(r"(\d+)(?:-(\d+))?", str(meta.get("page_range") or ""))
            # Multi-page chunks cannot identify which page supports the answer.
            if not source or not page or (page[2] and page[1] != page[2]):
                continue
            key = (source, page[1])
            if key in visited:
                continue
            visited.add(key)
            # A procedure often continues with its illustration on the next page.
            nearby_pages = [page[1], str(int(page[1]) + 1)]
            filters = [{"source_doc_name": source}, {"container_type": "pictures"},
                       {"page_range": {"$in": [value for number in nearby_pages for value in (number, f"{number}-{number}")]}}]
            if machine_code != "ALL":
                filters.append({"machine_code": {"$contains": machine_code.strip()}})
            result = collection.get(where={"$and": filters}, include=["documents", "metadatas"])
            for chunk_id, text, metadata in zip(result["ids"], result["documents"], result["metadatas"]):
                path = metadata.get("asset_path")
                if not path or path in seen_paths or not (text or "").strip():
                    continue
                seen_paths.add(path)
                figures.append(RetrievalItem(
                    id=chunk_id, text=text, score=None, metadata=metadata,
                    extra={"retrieval_group": "document", "related_figure_candidate": True},
                ))
                if len(figures) == 5:
                    break
            if len(figures) == 5:
                break
        candidates = [*items, *figures]
        # An explicit connector/part identifier disambiguates similar-looking parts.
        identifiers = [word for word in re.findall(r"\b[A-Za-z][A-Za-z0-9]*(?:[-.][A-Za-z0-9]+)*\b", query)
                       if any(character.isdigit() for character in word)]
        matching = {item.id for item in candidates if item.metadata.get("container_type") == "pictures"
                    and any(re.search(r"(?<![\w.-])" + re.escape(word) + r"(?![\w.-])", item.text, re.I)
                            for word in identifiers)}
        return [item for item in candidates if not matching or item.metadata.get("container_type") != "pictures"
                or item.id in matching]

    def get_context(self, query: str, machine_code: str = "ALL") -> tuple[str, list[str], list[str], list[dict]]:
        result = self.search(query=query, machine_code=machine_code)
        result.items = self._with_page_figures(result.items, machine_code, query)

        context_parts = []
        imgs = []
        tables = []
        chunks = []

        for index, item in enumerate(result.items, start=1):
            meta = item.metadata
            safe_meta = self._to_json_safe(meta)
            source = safe_meta.get("source_doc_name", "unknown")
            container_type = safe_meta.get("container_type", "texts")
            asset_path = safe_meta.get("asset_path")

            kind = (f"[그림 근거 후보: 설명과 직접 관련될 때만 인용]\n"
                    f"[절: {safe_meta.get('section_title', '')}; 페이지: {safe_meta.get('page_range', '')}]\n"
                    if container_type == "pictures" else "")
            page = f" · PDF {safe_meta['page_range']}쪽" if item.extra.get("manual_scope") and safe_meta.get("page_range") else ""
            scope = item.extra.get("manual_scope")
            manual = f" · {scope} 매뉴얼" if scope else ""
            context_parts.append(f"[chunk:{index}]\n[문서: {source}{page}{manual}]\n{kind}{item.text}")

            chunks.append({
                "index": index,
                "retrieval_rank": index,
                "document": item.text,
                "metadata": safe_meta,
                **item.extra,
            })

            if asset_path and container_type == "pictures":
                imgs.append(asset_path)
            elif asset_path and container_type == "tables":
                tables.append(asset_path)

        context = "\n\n".join(context_parts)

        if result.context:
            context = f"{context}\n\n[참고 정보]\n{result.context}" if context else f"[참고 정보]\n{result.context}"

        return context, imgs, tables, chunks

class ChromaRetriever(BaseRetriever):
    def __init__(self, config: Config, use_bm25: bool = False):
        super().__init__(config)
        self.use_bm25 = use_bm25
        from app.core.machine_search import MachineSearch
        self.machine_search = MachineSearch(config)
        self.bm25 = None

    def _query_collection(self, machine_code, **query_args):
        if getattr(self, "machine_search", None) is not None:
            return self.machine_search.query(machine_code, self.embedding_fn, **query_args)
        return self.collection.query(**query_args)

    def _vector_search(self, query: str, machine_code: str, top_k: int, filenames=()) -> list[dict]:
        query_args = {
            "query_texts": [query],
            "n_results": top_k,
            "include": ["documents", "metadatas", "distances"],
        }
        if machine_code != "ALL":
            query_args["where"] = {"machine_code": {"$contains": machine_code.strip()}}
        if filenames:
            query_args["filenames"] = filenames

        results = self._query_collection(machine_code, **query_args)
        items: list[dict] = []

        for rank, (chunk_id, doc, meta, dist) in enumerate(
            zip(
                results.get("ids", [[]])[0],
                results.get("documents", [[]])[0],
                results.get("metadatas", [[]])[0],
                results.get("distances", [[]])[0],
            ),
            start=1,
        ):
            distance = float(dist) if dist is not None else None
            items.append({
                "id": chunk_id,
                "document": doc,
                "metadata": meta or {},
                "distance": distance,
                "similarity": (1 - distance) if distance is not None else None,
                "bm25_score": None,
                "vector_rank": rank,
                "bm25_rank": None,
                "rrf_score": None,
            })

        return items

    def search(self, query: str, top_k: int = 5, machine_code: str = "ALL", *, source_files=None, **kwargs) -> RetrievalResult:
        top_k = top_k or self.config.vector_db.retrieval_k
        candidate_k = max(top_k * 4, 20)

        machine = self.config.machines.get(machine_code, {})
        docs = machine.get("document")
        docs = docs if isinstance(docs, dict) else {}
        controller = re.search(r"컨트롤러|제어기|CNC|FANUC|화낙", query, re.I)
        parameter_query = PARAMETER_TERM.search(query)
        group = "controller" if controller else "manual"
        if re.search(r"보수\s*(?:매뉴얼|메뉴얼|설명서)", query):
            purpose = "maintenance"
        elif re.search(r"(?:장비|기계)\s*(?:매뉴얼|메뉴얼|설명서|파라미터)", query):
            group, purpose = "manual", "any"
        elif parameter_query:
            group, purpose = "controller", "parameter"
        elif re.search(r"조작|운전\s*순서", query):
            purpose = "operation"
        else:
            purpose = None
        filenames = [doc["filename"] for doc in docs.get(group, []) if isinstance(doc, dict)
                     and doc.get("manual_type") and purpose in ("any", doc["manual_type"])]
        if source_files is not None:
            if not source_files:
                return RetrievalResult(items=[], context="")
            filenames = source_files
        scoped_parameter = parameter_query and purpose in ("parameter", "any") and source_files is None
        parameter_bookmarks = scoped_parameter and purpose == "parameter"
        bookmark_files = filenames
        note = ""
        label = ""
        def ranked_hits(files, vector_items):
            if self.use_bm25:
                return self._rrf_merge(vector_items, self._bm25_search(query, machine_code, candidate_k, files))
            return vector_items

        if scoped_parameter and docs:
            from pipeline.ingestion.machine_resolver import machine_documents
            books = machine_documents(machine, "manual")
            parameter_books = [doc["filename"] for doc in docs.get("controller", [])
                               if isinstance(doc, dict) and doc.get("manual_type") == "parameter"]
            controller_books = parameter_books or machine_documents(machine, "controller")
            explicit_controller = re.search(r"(?:컨트롤러|제어기|CNC|FANUC|화낙)\s*(?:매뉴얼|메뉴얼|설명서)", query, re.I)
            groups = []
            if (group == "controller" or explicit_controller) and controller_books:
                controller_label = "컨트롤러 파라미터" if parameter_books else "컨트롤러"
                groups.append((controller_label, controller_books))
            if books and (group == "manual" or not explicit_controller):
                groups.append(("장비", books))
            merged_items = []
            for scope, files in groups:
                hits = self._vector_search(query, machine_code, candidate_k, files)
                merged_items.extend({**hit, "manual_scope": scope} for hit in ranked_hits(files, hits))
            filenames = parameter_books
            if parameter_bookmarks:
                bookmark_files = parameter_books
            note = ("검색 후보는 관련성이 검증되지 않았다. 장비 이름이나 축 이름만 같은 페이지는 제외한다. "
                    "질문의 기능을 직접 설명하는 문서만 인용한다. 같은 기능에 대한 장비별 추가 조건이 "
                    "명시됐을 때만 컨트롤러 설명 뒤에 그 조건을 보충한다. "
                    "사용자 의도가 모호하고 출처 선택에 따라 답이 달라질 때만 각 매뉴얼의 관련 내용을 "
                    "인용과 함께 한 줄씩 소개하고 어느 설명을 원하는지 물으세요.")
        else:
            vector_items = self._vector_search(query, machine_code, candidate_k, filenames)
            if source_files is None and filenames:
                if vector_items:
                    label = "컨트롤러" if group == "controller" else "장비"
                    note = (f"{machine['machine_name']} ({machine['machine_controller']} {machine['machine_ver']}) "
                            f"{label} 매뉴얼 기준임을 밝히고, 본문이 뒷받침하는 내용만 인용하세요.")
                else:
                    note = "지정한 매뉴얼의 검색 근거가 없어 다른 문서를 검색했습니다. 실제 문서의 종류와 출처를 명시하세요."
                    filenames = []
                    vector_items = self._vector_search(query, machine_code, candidate_k)
            merged_items = ranked_hits(filenames, vector_items)

        raw_items: list[RetrievalItem] = []
        for item in merged_items:
            raw_items.append(
                RetrievalItem(
                    id=item["id"],
                    text=item["document"],
                    score=item.get("similarity"),
                    metadata=item.get("metadata", {}),
                    extra={
                        **({"manual_scope": scope} if (scope := item.get("manual_scope", label)) else {}),
                        "distance": item.get("distance"),
                        "similarity": item.get("similarity"),
                        "vector_rank": item.get("vector_rank"),
                        "bm25_rank": item.get("bm25_rank"),
                        "bm25_score": item.get("bm25_score"),
                        "rrf_score": item.get("rrf_score"),
                    },
                )
            )

        if any(_manual_section_name(item.metadata) in CONTENTS_SECTIONS | INDEX_SECTIONS for item in raw_items):
            raw_items = _resolve_contents(raw_items, query, self.config, machine)
        topic = _manual_topic_words(query)
        if topic and not (parameter_query and re.search(r"\d{3,}", query)):
            has_matching_contents = any(
                "contents_section" in item.extra
                and topic <= _manual_topic_words(_manual_section_name(item.metadata))
                for item in raw_items
            )
            if not has_matching_contents:
                bookmark_hits = _manual_bookmark_hits(
                    topic, self.config, machine, bookmark_files, parameter=parameter_bookmarks,
                    controller_only=bool(controller and not bookmark_files),
                )
                if parameter_bookmarks and bookmark_hits:
                    bookmark_sections = {item.metadata["source_doc_name"]: item.extra["bookmark_section"] for item in bookmark_hits}
                    raw_items = [
                        item for item in raw_items
                        if ((section := bookmark_sections.get(item.metadata.get("source_doc_name"))) is None
                            or _manual_section_name(item.metadata).partition(" ")[0] == section)
                    ]
                if bookmark_hits and bookmark_files and not filenames:
                    note = "지정한 매뉴얼의 PDF 본문을 찾았습니다. 본문이 뒷받침하는 내용만 인용하세요."
                raw_items = bookmark_hits + raw_items
        items = _deduplicate_items(raw_items, top_k)
        if scoped_parameter and top_k > 1 and len(items) == top_k and all(
            item.extra.get("manual_scope", "").startswith("컨트롤러") for item in items
        ):
            controller_texts = {_content_key(item.text) for item in items}
            supplement = next((item for item in raw_items if item.extra.get("manual_scope") == "장비"
                               and _content_key(item.text) not in controller_texts), None)
            if supplement is not None:
                items[-1] = supplement
        elif not scoped_parameter and top_k > 1 and len(items) == top_k and not any(
            "contents_section" in item.extra or "bookmark_section" in item.extra for item in items
        ):
            # Section evidence can rank below the general search even after we
            # have verified the heading and searched its body.
            selected_texts = {_content_key(item.text) for item in items}
            section_hit = next((item for item in raw_items if "contents_section" in item.extra
                                and _content_key(item.text) not in selected_texts), None)
            if section_hit is not None:
                items[-1] = section_hit
        if filenames and purpose == "parameter":
            # Indexed tables and illustrations can omit the bit number or the conditions beside them.
            import pymupdf
            from app.factories.machines import DATA_ROOT
            matched_sections = {}
            if scoped_parameter and len(_manual_topic_words(query)) == 1 and not re.search(r"\d{3,}", query):
                for item in items:
                    if section := item.extra.get("contents_section"):
                        matched_sections.setdefault(item.metadata["source_doc_name"], set()).add(section)
            for filename in filenames:
                path = DATA_ROOT / self.config.id / "inputs/originPDF/controller" / Path(filename).name
                if not path.is_file():
                    continue
                with pymupdf.open(path) as pdf:
                    for hit in items:
                        meta = hit.metadata
                        page = re.fullmatch(r"(\d+)(?:-(\d+))?", str(meta.get("page_range", "")))
                        if meta.get("source_doc_name") != path.stem or not page:
                            continue
                        first, last = int(page[1]), int(page[2] or page[1])
                        # Keep long sections as ranked excerpts to fit the answer context.
                        if not 1 <= first <= last <= len(pdf) or last - first > 2:
                            continue
                        if meta.get("context_scope") != "pdf_page":
                            pages = [pdf[n - 1].get_text(sort=True).strip() for n in range(first, last + 1)]
                            if not all(pages):
                                continue
                            hit.text = "\n\n".join(f"[PDF {n}쪽]\n{body}" for n, body in enumerate(pages, first))
                        # A bit definition may continue from the previous page before the next number heading.
                        references = {}
                        for symbol, number, bit in re.findall(
                            r"\b([A-Za-z][A-Za-z0-9]*)\s*\(No\.\s*(\d+)#(\d)\)", hit.text
                        ):
                            references.setdefault((symbol, bit), set()).add(number)
                        for (symbol, bit), numbers in references.items():
                            if len(numbers) == 1:
                                hit.text = re.sub(
                                    rf"(?m)^([ \t]*#{bit}[ \t]+{symbol})\b",
                                    rf"\1 (No.{next(iter(numbers))}#{bit})", hit.text,
                                )
                        hit.metadata = {**meta, "container_type": "texts", "asset_path": "", "context_scope": "pdf_page"}
            if matched_sections:
                items = [item for item in items if (
                    item.metadata.get("source_doc_name") not in matched_sections
                    or _manual_section_name(item.metadata).partition(" ")[0]
                    in matched_sections[item.metadata["source_doc_name"]]
                )]
            if source_files is None:
                items = _focus_parameter_range(items, query)
            items = _deduplicate_items(items, top_k)
        return RetrievalResult(items=items, context=note)

class LadderRetriever(ChromaRetriever):
    def __init__(self, config: Config):
        super().__init__(config, use_bm25=True)
        project_root = Path(__file__).resolve().parents[3]
        structure_dir = project_root / "pipeline" / "data" / self.config.id / "ladder" / "struct"
        self.ladder_linker = LadderLinker(structure_dir)

    def _where_for_container(self, container_type: str, machine_code: str) -> dict:
        container_filter = (
            {"container_type": "ladder"}
            if container_type == "ladder"
            else {"container_type": {"$ne": "ladder"}}
        )

        if machine_code == "ALL":
            return container_filter

        return {
            "$and": [
                container_filter,
                {"machine_code": {"$contains": machine_code.strip()}},
            ]
        }

    def _vector_search(
        self,
        query: str,
        machine_code: str,
        top_k: int,
        container_type: str,
    ) -> list[dict]:
        results = self._query_collection(
            machine_code,
            query_texts=[query],
            n_results=top_k,
            where=self._where_for_container(container_type, machine_code),
            include=["documents", "metadatas", "distances"],
        )

        items: list[dict] = []
        for rank, (chunk_id, doc, meta, dist) in enumerate(
            zip(
                results.get("ids", [[]])[0],
                results.get("documents", [[]])[0],
                results.get("metadatas", [[]])[0],
                results.get("distances", [[]])[0],
            ),
            start=1,
        ):
            distance = float(dist) if dist is not None else None
            items.append({
                "id": chunk_id,
                "document": doc,
                "metadata": meta or {},
                "distance": distance,
                "similarity": (1 - distance) if distance is not None else None,
                "bm25_score": None,
                "vector_rank": rank,
                "bm25_rank": None,
                "rrf_score": None,
            })

        return items

    def _bm25_search_by_container(
        self,
        query: str,
        machine_code: str,
        top_k: int,
        container_type: str,
    ) -> list[dict]:
        bundle = self._bm25_bundle(machine_code)
        if bundle is None:
            return []

        scores = bundle["bm25"].get_scores(tokenize_for_bm25(query))
        order = np.argsort(-scores)
        items: list[dict] = []

        for index in order:
            index = int(index)
            meta = bundle["metadatas"][index] or {}
            is_ladder = meta.get("container_type") == "ladder"
            if (container_type == "ladder") != is_ladder:
                continue
            if machine_code != "ALL" and not self._matches_machine(meta, machine_code):
                continue

            items.append({
                "id": bundle["ids"][index],
                "document": bundle["documents"][index],
                "metadata": meta,
                "distance": None,
                "similarity": None,
                "bm25_score": float(scores[index]),
                "vector_rank": None,
                "bm25_rank": len(items) + 1,
            })
            if len(items) >= top_k:
                break

        return items

    def _search_container(
        self,
        query: str,
        machine_code: str,
        top_k: int,
        container_type: str,
    ) -> list[RetrievalItem]:
        candidate_k = max(top_k * 4, 20)
        vector_items = self._vector_search(query, machine_code, candidate_k, container_type)
        bm25_items = self._bm25_search_by_container(query, machine_code, candidate_k, container_type)
        merged_items = self._rrf_merge(vector_items, bm25_items)
        retrieval_group = "ladder" if container_type == "ladder" else "document"

        raw_items = [
            RetrievalItem(
                id=item["id"],
                text=item["document"],
                score=item.get("similarity"),
                metadata=item.get("metadata", {}),
                extra={
                    "retrieval_group": retrieval_group,
                    "distance": item.get("distance"),
                    "similarity": item.get("similarity"),
                    "vector_rank": item.get("vector_rank"),
                    "bm25_rank": item.get("bm25_rank"),
                    "bm25_score": item.get("bm25_score"),
                    "rrf_score": item.get("rrf_score"),
                },
            )
            for item in merged_items
        ]
        return _deduplicate_items(raw_items, top_k)

    def _profile_ladder_items(
        self,
        seed_nblocks: list[str],
        machine_code: str,
    ) -> list[RetrievalItem]:
        items = []
        for nblock in seed_nblocks:
            where = self._where_for_container("ladder", machine_code)
            if "$and" in where:
                where = {"$and": [*where["$and"], {"section_title": nblock}]}
            else:
                where = {"$and": [where, {"section_title": nblock}]}

            result = self.machine_search.get(
                machine_code,
                where=where,
            )
            for chunk_id, document, metadata in zip(
                result.get("ids", []),
                result.get("documents", []),
                result.get("metadatas", []),
            ):
                items.append(RetrievalItem(
                    id=chunk_id,
                    text=document,
                    score=None,
                    metadata=metadata or {},
                    extra={
                        "retrieval_group": "ladder",
                        "profile_seed": True,
                    },
                ))
        return items

    def search(
        self,
        query: str,
        top_k: int = 5,
        machine_code: str = "ALL",
        intent_type: str = "troubleshooting",
        **kwargs,
    ) -> RetrievalResult:
        top_k = top_k or self.config.vector_db.retrieval_k
        query_plan = self.ladder_linker.build_query_plan(query)
        search_query = query_plan["expanded_query"]
        ladder_limit = max(top_k, len(query_plan["seed_nblocks"]))
        document_items = self._search_container(search_query, machine_code, top_k, "document")
        if (re.search(r"(?:매뉴얼|설명서).{0,20}(?:그림|이미지|사진)", query)
                and not re.search(r"래더|\b(?:ladder|PLC|PMC)\b", query, re.I)):
            return RetrievalResult(items=document_items)
        ladder_candidates = self._search_container(search_query, machine_code, max(ladder_limit * 4, 20), "ladder")
        seeded_items = self._profile_ladder_items(query_plan["seed_nblocks"], machine_code)
        ladder_items = _deduplicate_items([*seeded_items, *ladder_candidates], max(ladder_limit * 4, 20))
        linked_addresses = self.ladder_linker.linked_addresses(
            question=query,
            document_texts=[item.text for item in document_items],
            profile_addresses=query_plan["addresses"],
        )
        ladder_items = self.ladder_linker.rerank(
            ladder_items,
            linked_addresses,
            seed_nblocks=query_plan["seed_nblocks"],
        )[:ladder_limit]
        trace_roots = ladder_items[:2]
        for item in trace_roots:
            item.extra["trace_root"] = True

        trace_lines = self.ladder_linker.trace(trace_roots, intent_type=intent_type)

        return RetrievalResult(
            items=[*document_items, *ladder_items],
            context="\n".join(trace_lines),
        )

    def get_context(
        self,
        query: str,
        machine_code: str = "ALL",
        intent_type: str = "troubleshooting",
    ):
        result = self.search(
            query=query,
            machine_code=machine_code,
            intent_type=intent_type,
        )
        grouped_items = {
            "document": self._with_page_figures(
                [item for item in result.items if item.extra.get("retrieval_group") == "document"], machine_code, query),
            "ladder": [item for item in result.items if item.extra.get("retrieval_group") == "ladder"],
        }

        context_sections = []
        imgs = []
        tables = []
        chunks = []
        index = 0

        for group, title in (("document", "문서 근거"), ("ladder", "래더 근거")):
            parts = []
            for item in grouped_items[group]:
                index += 1
                meta = self._to_json_safe(item.metadata)
                if group == "ladder":
                    block = self.ladder_linker.blocks.get(str(meta.get("section_title") or "").strip())
                    if block:
                        meta["ladder_diagram"] = block["diagram"]
                source = meta.get("source_doc_name", "unknown")
                container_type = meta.get("container_type", "texts")
                asset_path = meta.get("asset_path")
                kind = (f"[그림 근거 후보: 설명과 직접 관련될 때만 인용]\n"
                        f"[절: {meta.get('section_title', '')}; 페이지: {meta.get('page_range', '')}]\n"
                        if container_type == "pictures" else "")
                parts.append(f"[chunk:{index}]\n[문서: {source}]\n{kind}{item.text}")
                chunks.append({
                    "index": index,
                    "retrieval_rank": index,
                    "document": item.text,
                    "metadata": meta,
                    **item.extra,
                })

                if asset_path and container_type == "pictures":
                    imgs.append(asset_path)
                elif asset_path and container_type == "tables":
                    tables.append(asset_path)

            if parts:
                context_sections.append(f"[{title}]\n" + "\n\n".join(parts))

        if result.context:
            context_sections.append(result.context)

        context_payload = "\n\n".join(context_sections), imgs, tables, chunks
        return context_payload

class FAISSRetriever(BaseRetriever):
    def __init__(self, config: Config, use_bm25: bool = False):
        super().__init__(config)
        self.use_bm25 = use_bm25
        self.faiss_index = self._load_faiss_index()
        self.chunks_df = self._load_chunks_df()
        self.bm25 = self._load_bm25() if self.use_bm25 else None

    def _load_faiss_index(self):
        faiss_path = Path(self.config.vector_db.get_search_path("faiss")) / "faiss.index"
        if not faiss_path.exists():
            raise FileNotFoundError(f"FAISS index not found: {faiss_path}")
        return faiss.read_index(str(faiss_path))

    def _embed_query(self, query: str) -> np.ndarray:
        passage = f"passage: {query}"
        raw = self.embedding_fn([passage])
        arr = np.asarray(raw, dtype=np.float32).reshape(1, -1)
        faiss.normalize_L2(arr)
        return arr

    def _vector_search(self, query: str, machine_code: str, top_k: int) -> list[dict]:
        query_vec = self._embed_query(query)
        scores, indices = self.faiss_index.search(query_vec, top_k)

        items: list[dict] = []

        for rank, (idx, score) in enumerate(zip(indices[0], scores[0]), start=1):
            if idx < 0:
                continue

            row = self.chunks_df.iloc[int(idx)].to_dict()
            meta = row.get("metadata") or {}

            if machine_code != "ALL" and not self._matches_machine(meta, machine_code):
                continue

            doc = str(row.get("page_content") or "").strip()
            row_id = str(row.get("id") or "").strip()
            meta_chunk_id = str(meta.get("chunk_id") or "").strip()
            chunk_id = row_id or meta_chunk_id or str(idx)

            items.append({
                "id": chunk_id,
                "document": doc,
                "metadata": meta,
                "distance": None,
                "similarity": float(score),
                "bm25_score": None,
                "vector_rank": rank,
                "bm25_rank": None,
            })

        return items

    def search(self, query: str, top_k: int = 5, machine_code: str = "ALL", **kwargs) -> RetrievalResult:
        top_k = top_k or self.config.vector_db.retrieval_k
        candidate_k = max(top_k * 4, 20)

        vector_items = self._vector_search(query, machine_code, candidate_k)

        if self.use_bm25:
            bm25_items = self._bm25_search(query, machine_code, candidate_k)
            merged_items = self._rrf_merge(vector_items, bm25_items)
        else:
            merged_items = vector_items

        raw_items: list[RetrievalItem] = []
        for item in merged_items:
            raw_items.append(
                RetrievalItem(
                    id=item["id"],
                    text=item["document"],
                    score=item.get("similarity"),
                    metadata=item.get("metadata", {}),
                    extra={
                        "distance": item.get("distance"),
                        "similarity": item.get("similarity"),
                        "vector_rank": item.get("vector_rank"),
                        "bm25_rank": item.get("bm25_rank"),
                        "bm25_score": item.get("bm25_score"),
                        "rrf_score": item.get("rrf_score"),
                    },
                )
            )

        items = _deduplicate_items(raw_items, top_k)
        return RetrievalResult(items=items, context="")

class KGRetriever(BaseRetriever):
    def __init__(self, config: Config):
        super().__init__(config)
        self.kg = self._load_kg()

    def _load_kg(self):
        kg_path = Path(self.config.vector_db.get_search_path("kg")) / "kg.pkl"
        if not kg_path.exists():
            raise FileNotFoundError(f"KG bundle not found: {kg_path}")
        with kg_path.open("rb") as f:
            return pickle.load(f)

    def _embed_query(self, query: str) -> np.ndarray:
        passage = f"passage: {query}"
        raw = self.embedding_fn([passage])
        arr = np.asarray(raw, dtype=np.float32).reshape(1, -1)
        faiss.normalize_L2(arr)
        return arr[0]

    def search(
        self,
        query: str,
        top_k: int = 5,
        machine_code: str = "ALL",
        **kwargs,
    ) -> RetrievalResult:
        top_k = top_k or self.config.vector_db.retrieval_k

        g = self.kg["g"]
        entity_list = self.kg["entity_list"]
        entity_embs = self.kg["entity_embs"]
        triple_embs = self.kg["triple_embs"]
        edge_to_row = self.kg["edge_to_row"]

        query_emb = self._embed_query(query)

        seeds = match_entities(
            query_emb=query_emb,
            entity_embs=entity_embs,
            entity_list=entity_list,
            top_k=max(top_k, 5),
            min_score=0.5,
        )
        seed_entities = [name for name, _ in seeds]
        print(f"seed_entities: {seed_entities}")

        if not seed_entities:
            return RetrievalResult(items=[], context="")

        triples, _sections, graph_scores = expand_bfs(
            g=g,
            seeds=seed_entities,
            query_emb=query_emb,
            triple_embs=triple_embs,
            edge_to_row=edge_to_row,
            max_triples=max(top_k * 4, 20),
            min_edge_score=0.30,
            max_depth=4,
        )

        raw_items: list[RetrievalItem] = []

        for rank, (triple, score) in enumerate(zip(triples, graph_scores), start=1):
            s, p, o = triple

            matched_meta = None
            matched_chunk_id = None
            matched_doc_name = ""
            matched_section_title = ""
            matched_page_range = ""
            matched_machine_code = None

            for u, v, k, d in g.edges(keys=True, data=True):
                surface = d.get("surface")
                if surface != triple:
                    continue

                chunk_ids = sorted(d.get("chunk_ids") or [])
                sections = sorted(d.get("sections") or [])
                edge_machine_code = d.get("machine_code")

                if chunk_ids:
                    matched_chunk_id = chunk_ids[0]

                if sections:
                    matched_section_title = sections[0]

                candidate_passage_nodes = []
                for entity_node in (u, v):
                    if not g.has_node(entity_node):
                        continue

                    for _, nb, _k2, d2 in g.out_edges(entity_node, keys=True, data=True):
                        if d2.get("predicate") != "appears_in":
                            continue
                        if not g.has_node(nb):
                            continue
                        nb_data = g.nodes[nb]
                        if nb_data.get("kind") != "passage":
                            continue
                        candidate_passage_nodes.append(nb)

                for passage_node in candidate_passage_nodes:
                    node_data = g.nodes[passage_node]
                    node_chunk_id = str(node_data.get("chunk_id") or "").strip()

                    if matched_chunk_id and node_chunk_id != matched_chunk_id:
                        continue

                    matched_chunk_id = matched_chunk_id or node_chunk_id
                    matched_doc_name = str(node_data.get("doc_name") or "").strip()
                    matched_section_title = matched_section_title or str(node_data.get("section_title") or "").strip()
                    matched_page_range = str(node_data.get("page_range") or "").strip()
                    matched_machine_code = node_data.get("machine_code")
                    break

                matched_machine_code = matched_machine_code or edge_machine_code

                matched_meta = {
                    "chunk_id": str(matched_chunk_id or "").strip(),
                    "source_doc_name": matched_doc_name,
                    "section_title": matched_section_title,
                    "page_range": matched_page_range,
                    "machine_code": matched_machine_code,
                }
                break

            if machine_code != "ALL":
                if not matched_meta or not self._matches_machine(matched_meta, machine_code):
                    continue

            text_lines = [
                f"[triple] ({s}, {p}, {o})",
            ]
            if matched_section_title:
                text_lines.append(f"[section] {matched_section_title}")
            if matched_doc_name:
                text_lines.append(f"[document] {matched_doc_name}")
            if matched_page_range:
                text_lines.append(f"[pages] {matched_page_range}")
            if matched_chunk_id:
                text_lines.append(f"[chunk_id] {matched_chunk_id}")

            raw_items.append(
                RetrievalItem(
                    id=str(matched_chunk_id or f"triple-{rank}"),
                    text="\n".join(text_lines),
                    score=float(score),
                    metadata=matched_meta or {},
                    extra={
                        "similarity": float(score),
                        "graph_rank": rank,
                        "seed_entities": seed_entities,
                        "triple": [s, p, o],
                        "section": matched_section_title,
                        "doc_name": matched_doc_name,
                        "page_range": matched_page_range,
                        "chunk_id": matched_chunk_id,
                    },
                )
            )

        items = _deduplicate_items(raw_items, top_k)

        graph_context_lines = []
        for item in items:
            triple = item.extra.get("triple")
            sim = item.extra.get("similarity")
            if triple:
                graph_context_lines.append(
                    f"- ({triple[0]}, {triple[1]}, {triple[2]}) score={sim:.4f}"
                )

        return RetrievalResult(
            items=items,
            context="\n".join(graph_context_lines),
        )

class MultimodalRetriever(BaseRetriever):
    def __init__(self, config: Config):
        super().__init__(config)
        self.mm_embs, self.mm_meta = self._load_multimodal_index()
        self.encoder = ColpaliEmbedder()
        self.chunks_df = self._load_chunks_df()

    def _load_multimodal_index(self) -> tuple[list[torch.Tensor], pd.DataFrame]:
        mm_path = Path(self.config.vector_db.get_search_path("multimodal"))
        emb_path = mm_path / "img_emb.pt"
        meta_path = mm_path / "img_meta.parquet"

        if not emb_path.exists():
            raise FileNotFoundError(f"Multimodal embeddings not found: {emb_path}")
        if not meta_path.exists():
            raise FileNotFoundError(f"Multimodal metadata not found: {meta_path}")

        return torch.load(emb_path, weights_only=False), pd.read_parquet(meta_path)

    def _page_matches(self, page_range: str, page_num: int | None) -> bool:
        if page_num is None:
            return True

        raw = str(page_range or "").strip()
        if not raw:
            return False

        target = int(page_num)

        if raw.isdigit():
            return int(raw) == target

        if "-" in raw:
            left, right = raw.split("-", 1)
            left = left.strip()
            right = right.strip()

            if left.isdigit() and right.isdigit():
                start = int(left)
                end = int(right)
                return start <= target <= end

        if "," in raw:
            parts = [p.strip() for p in raw.split(",")]
            return any(p.isdigit() and int(p) == target for p in parts)

        return raw == str(target)

    def _find_page_chunks(self, page_num: int | None) -> list[dict[str, Any]]:
        matched_chunks: list[dict[str, Any]] = []

        for _, chunk_row in self.chunks_df.iterrows():
            chunk_dict = chunk_row.to_dict()
            chunk_meta = chunk_dict.get("metadata") or {}
            chunk_page_range = chunk_dict.get("page_range") or chunk_meta.get("page_range")

            if self._page_matches(chunk_page_range, page_num):
                matched_chunks.append(chunk_dict)

        return matched_chunks

    def search(
        self,
        query: str,
        top_k: int = 5,
        machine_code: str = "ALL",
        **kwargs,
    ) -> RetrievalResult:
        top_k = top_k or self.config.vector_db.retrieval_k

        query_emb = self.encoder.embed_query(query)
        scores = self.encoder.score(query_emb, self.mm_embs)

        rows = self.mm_meta.to_dict("records")

        scored_rows: list[dict[str, Any]] = []

        for row, score in zip(rows, scores):
            row_copy = dict(row)
            row_copy["_score"] = float(score)
            scored_rows.append(row_copy)

        scored_rows.sort(key=lambda item: item["_score"], reverse=True)
        candidate_k = max(top_k * 5, 20)
        scored_rows = scored_rows[:candidate_k]

        raw_items = []

        for rank, row in enumerate(scored_rows, start=1):
            doc_name = str(row.get("source_doc_name") or "").strip()
            page_num = row.get("page_num")
            image_path = str(row.get("image_path") or "").strip()
            row_machine_code = row.get("machine_code")

            # if machine_code != "ALL" and not self._matches_machine(
            #     {"machine_code": row_machine_code},
            #     machine_code,
            # ):
            #     continue

            matched_chunks = self._find_page_chunks(page_num)

            section_titles: list[str] = []
            seen_titles: set[str] = set()
            chunk_ids: list[str] = []
            chunk_texts: list[str] = []

            for matched_chunk in matched_chunks:
                chunk_meta = matched_chunk.get("metadata") or {}
                section_title = str(chunk_meta.get("section_title") or "").strip()
                chunk_id = str(chunk_meta.get("chunk_id") or "").strip()
                chunk_text = str(matched_chunk.get("page_content") or "").strip()

                if section_title and section_title not in seen_titles:
                    seen_titles.add(section_title)
                    section_titles.append(section_title)

                if chunk_id:
                    chunk_ids.append(chunk_id)

                if chunk_text:
                    chunk_texts.append(chunk_text)

            section_title_text = " / ".join(section_titles)
            chunk_text = "\n\n".join(chunk_texts)

            text_parts = [f"[이미지: {image_path}]"]
            if section_title_text:
                text_parts.append(f"[{section_title_text}]")
            if chunk_text:
                text_parts.append(chunk_text)

            raw_items.append(
                RetrievalItem(
                    id=f"{doc_name}:{page_num or rank}",
                    text=" ".join(text_parts),
                    score=float(row["_score"]),
                    metadata={
                        "source_doc_name": doc_name,
                        "page_range": str(page_num or "").strip(),
                        "asset_path": image_path,
                        "container_type": "pictures",
                        "machine_code": row_machine_code,
                        "section_title": section_title_text,
                        "chunk_ids": chunk_ids,
                    },
                    extra={
                        "similarity": float(row["_score"]),
                        "image_path": image_path,
                        "page_num": page_num,
                        "source_path": row.get("source_path"),
                        "doc_type": row.get("doc_type"),
                    },
                )
            )

        items = raw_items[:top_k]
        return RetrievalResult(items=items, context="")
