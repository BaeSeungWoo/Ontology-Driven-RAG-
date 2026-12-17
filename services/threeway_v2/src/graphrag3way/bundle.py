"""Read the document catalog and layout of one combined 3way index."""

import json
from pathlib import Path


def read_bundle(root: Path, *, legacy_catalog: Path | None = None) -> tuple[str, list[dict]]:
    manifests = list((root / "index").glob("*/manifest.json"))

    if len(manifests) != 1:
        raise ValueError("3way 번들에는 통합 인덱스 manifest.json이 하나 필요합니다.")
    
    index = manifests[0].parent
    corpus = index.name
    manifest = json.loads(manifests[0].read_text(encoding="utf-8-sig"))
    embeddings = (index / manifest["hipporag_model_dir"]).resolve()
    pages = root / "cache" / corpus

    # 필수 파일 존재 여부 확인
    if not embeddings.is_relative_to(index.resolve()) or not all(
        path.is_file() 
        for path in (
            pages / "all_pages.pt",             # PDF 페이지 임베딩
            pages / "all_pages.meta.parquet",   # PDF 페이지에 관한 부가 정보

            *(
                embeddings 
                / f"{name}_embeddings/vdb_{name}.parquet" 
                for name in ("chunk", "entity", "fact")     # 문단 / 개체 / 관계 사실 임베딩
              ),
        )
    ):
        raise ValueError("3way 번들의 페이지 또는 임베딩 파일이 누락되었습니다.")

    catalog = root / "documents.json"

    if legacy_catalog is not None and not catalog.exists():
        catalog = legacy_catalog

    docs = json.loads(catalog.read_text(encoding="utf-8-sig"))

    # 여러 문서를 하나의 통합 인덱스로 관리하기 때문에 offset 값이 문서가 바뀌는 페이지 지점
    offsets = json.loads((root / "data" / corpus / "page_offsets.json").read_text(encoding="utf-8-sig"))

    if not isinstance(docs, list) or not docs or not isinstance(offsets, list):
        raise ValueError("3way 번들의 문서 목록 또는 페이지 범위가 잘못되었습니다.")
    
    names = set()
    document_ids = set()
    end = 0

    for doc in sorted(docs, key=lambda row: row["offset"]):
        filename, document_id = doc["filename"], doc["bundle_doc"]

        if (not isinstance(filename, str) or not filename.lower().endswith(".pdf")
                or "/" in filename or "\\" in filename or filename.casefold() in names
                or not isinstance(document_id, str) or not document_id or document_id in document_ids
                or type(doc["pages"]) is not int or doc["pages"] <= 0
                or type(doc["offset"]) is not int or doc["offset"] != end):
            raise ValueError("3way 번들의 문서명 또는 페이지 범위가 잘못되었습니다.")
        
        names.add(filename.casefold())
        document_ids.add(document_id)
        end += doc["pages"]

    if (sorted((d["doc"], d["offset"], d["pages"]) for d in offsets)
            != sorted((d["bundle_doc"], d["offset"], d["pages"]) for d in docs)):
        raise ValueError("3way 색인의 문서명 또는 페이지 범위가 문서 목록과 다릅니다.")

    # corpus - 통합 인덱스 이름
    # docs - 문서 목록과 페이지 정보
    return corpus, docs
