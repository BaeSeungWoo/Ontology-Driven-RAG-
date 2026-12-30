"""Run g3w on Windows and delegate model inference to the GPU tunnel."""

from contextlib import redirect_stdout
from functools import lru_cache
import hashlib
from itertools import zip_longest
import json
import logging
from pathlib import Path
import sys
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

from graphrag3way.bundle import read_bundle
from graphrag3way.gpu import GPUClient, GPUInferenceError

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def bundle_contents(data_root: Path):
    return read_bundle(data_root, legacy_catalog=ROOT / "documents.json")


@lru_cache(maxsize=1)
def generator(data_root: Path):
    sys.path.insert(0, str(ROOT / "original-api"))
    import eval_lowmem  # noqa: F401  # Apply the original index memory patches.
    from graphrag3way.cli import _generator
    import file_backed  # noqa: F401  # Keep the large arrays file-backed.

    corpus, _ = bundle_contents(data_root)
    pages = data_root / "cache" / corpus / "all_pages.pt"
    engine, _ = _generator(SimpleNamespace(
        index_dir=data_root / "index" / corpus,
        mm_emb=pages,
        mm_query_cache=pages.with_name("q.npz"),
    ), [], gpu=GPUClient())
    return engine


def documents(data_root):
    return bundle_contents(data_root)[1]


def set_scope(engine, selected):
    """The pipe runs one request at a time. Reset all three candidate masks on each call."""
    import numpy as np

    service, images = engine.service, engine.multimodal
    if selected is None:
        service.passage_scope = service.table_scope = images.page_scope = None
        return
    names = {doc["bundle_doc"] for doc in selected}
    service.passage_scope = np.fromiter((
        images.chunks[int(content.partition(":")[0])]["source_doc"] in names
        for content in service.passages["content"]
    ), dtype=bool)
    service.table_scope = np.fromiter((
        Path(table["metadata"]["document_file"]).stem in names for table in service.tables
    ), dtype=bool)
    images.page_scope = [i for i, row in enumerate(images.meta) if row["doc_name"] in names]


def pdf_evidence(engine, docs, branch, item):
    from graphrag3way.multimodal import page_span

    kind = "texts"
    if item["type"] == "passage":
        position, separator, text = item["content"].partition(":")
        chunks = engine.multimodal.chunks
        if not separator or not position.isdecimal() or int(position) >= len(chunks):
            raise ValueError(f"색인 문단 위치 {position!r}를 원본 PDF에 연결할 수 없습니다.")
        chunk = chunks[int(position)]
        start, end = page_span(chunk.get("pages"))
        title = chunk.get("title", "")
    elif item["type"] == "table":
        source = item.get("source") or {}
        pages = (source.get("merge") or {}).get("source_pages") or [source.get("page_no")]
        if not isinstance(pages, list) or not all(type(page) is int and page > 0 for page in pages):
            raise ValueError("표의 원본 PDF 페이지 정보를 확인할 수 없습니다.")
        start, end = min(pages), max(pages)
        title, kind = item["caption"], "tables"
        table = item["table"]
        rows = (" | ".join(str(cell) for cell in row) for row in [table["header"], *table["rows"]])
        text = "\n".join([f"Table: {title}", *rows])
    else:  # M returns the text or table on an image-retrieved page.
        source = item.get("source") or {}
        start, end = page_span(source.get("pages"))
        title = source.get("related_section", "")
        if source.get("table_idx") is not None:
            kind = "tables"
        text = item["content"].removeprefix(f"(page {item['id']}) ")

    doc = next((d for d in docs if d["offset"] < start <= end <= d["offset"] + d["pages"]), None)
    if doc is None:
        raise ValueError(f"색인 페이지 {start}-{end}의 원본 PDF를 찾을 수 없습니다.")
    first, last = start - doc["offset"], end - doc["offset"]
    page_range = str(first) if first == last else f"{first}-{last}"
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    return {"id": f"{doc['bundle_doc']}:{page_range}:{digest}", "text": text, "branch": branch,
            "metadata": {"source_doc_name": Path(doc["filename"]).stem, "page_range": page_range,
                         "section_title": title, "container_type": kind}}


def search(data_root, question, filenames=None, top_k=5, threeway_rules=None):
    docs = documents(data_root) 
    selected = None

    if filenames is not None:
        names = {name.casefold() for name in filenames}
        selected = [doc for doc in docs if doc["filename"].casefold() in names]
        if not selected:
            return []
    engine = generator(data_root)
    set_scope(engine, selected)
    branches = engine.collect_vmi(question, top_k, rewrite_prompt=(threeway_rules or {}).get("rewrite"))
    if engine.failed:
        raise ValueError(f"3way 검색에 실패했습니다 ({', '.join(engine.failed)}).")

    # Rank within each branch; graph scores, dense similarity and image scores use different scales.
    ordered = {}
    for hits in zip_longest(*(branches[label] for label in "IVM")):
        for label, hit in zip("IVM", hits):
            if hit is not None:
                evidence = pdf_evidence(engine, selected or docs, label, hit)
                ordered.setdefault(evidence["id"], evidence)
    return list(ordered.values())


def answer(data_root, question, emit=None, answer_format="", threeway_rules=None):
    docs = documents(data_root) # 문서 목록 확보
    engine = generator(data_root)
    set_scope(engine, None)
    items = []
    relation_chunks = {}

    # 검색과 답변 초안 생성이 끝난 후에 실행됨
    def prepare_citations(branches):
        mapped = {}

        for branch, hits in branches.items():
            mapped[branch] = []

            for hit in hits:
                try:
                    evidence = pdf_evidence(engine, docs, branch, hit)

                except ValueError:
                    logger.warning("Cannot map 3way source %s to a PDF page", hit["id"], exc_info=True)
                    continue

                index = len(items) + 1
                items.append({**evidence, "index": index})
                mapped[branch].append({**hit, "citation_index": index})

                if branch == "I" and hit["type"] == "passage":
                    for triple in hit.get("i_relations", ()):
                        relation_chunks.setdefault(tuple(triple), set()).add(index)

        return mapped

    # 실제 검색 및 답변 생성 시작
    result = engine.fusion_draft_vmi(
        question,                               # 질문
        top_k=5,                                # 검색 결과 개수 기준
        emit=emit,                              # 실시간 진행 상태 및 답변 전달
        prepare_citations=prepare_citations,    # 검색 근거와 원본 PDF 연결
        answer_format=answer_format,            # 공통 답변 형식 지시문
        threeway_rules=threeway_rules,
    )
    
    if result.get("branch_failed"):
        raise ValueError(f"3way 검색에 실패했습니다 ({', '.join(result['branch_failed'])}).")
    if not result["answer"].strip():
        raise ValueError("3way에서 빈 답변을 반환했습니다.")

    relations = [
        {"subject": subject, "predicate": predicate, "object": obj, "chunk_indices": sorted(indices)}
        for (subject, predicate, obj), indices in relation_chunks.items()
    ]

    # 최종 답변, 검색 건수, PDF근거, 출처 순서를 묶어 main()으로 반환
    return {"answer": result["answer"], "mode": result["mode"], "retrieved": result["retrieved"], "items": items,
            "threeway_citation_stats": result["citation_stats"],
            "threeway_i_relations": relations,
            "source_order": [[item["branch"], item["type"], item["id"]] for item in result["sources"]]}


def main(data_root):
    output = sys.stdout

    def emit(kind, data):
        print(
            json.dumps(
                {
                    "type": kind, 
                    "data": data
                 }, 
                 ensure_ascii=True
            ), 
            file=output, 
            flush=True
        )

    # 백엔드에서 실행했던 worker.stdin.write() 구간과 연결
    for line in sys.stdin:
        try:
            request = json.loads(line)
            operation = request.pop("operation")

            with redirect_stdout(sys.stderr):
                # prepare - 검색 엔진 사전 준비
                if operation == "prepare":
                    generator(data_root).service.prepare_integrated()
                    emit("ready", {})
                    continue

                # search - 검색 결과만 반환
                if operation == "search":
                    result = {"items": search(data_root, **request)}

                # answer - 답변 생성 후 반환
                # stream - 답변을 생성하면서 실시간 전달
                else:
                    result = answer(
                        data_root, 
                        request["question"], 
                        emit if operation == "stream" else None,
                        answer_format=request.get("answer_format", ""),
                        threeway_rules=request.get("threeway_rules"),
                    )
            emit("result", result)
        except BrokenPipeError:
            return
        except GPUInferenceError as exc:
            logger.exception("3way GPU inference failed")
            emit("error", str(exc))
        except Exception:
            logger.exception("3way request failed")
            emit("error", "로컬 3way 엔진이 질문을 처리하지 못했습니다. 실행 로그를 확인해 주세요.")


if __name__ == "__main__":
    main(Path(sys.argv[1]))


