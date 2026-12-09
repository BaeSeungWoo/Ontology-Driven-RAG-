"""Select registered manuals and restore parameter evidence from the original PDF."""

import re
from pathlib import Path


SCOPE_FALLBACK = "지정한 매뉴얼의 검색 근거가 없어 다른 문서를 검색했습니다. 실제 문서의 종류와 출처를 명시하세요."


def preferred_manuals(query, machine):
    docs = machine.get("document")
    docs = docs if isinstance(docs, dict) else {}
    controller = re.search(r"컨트롤러|제어기|CNC|FANUC|화낙", query, re.I)
    group = "controller" if controller else "manual"
    if re.search(r"보수\s*(?:매뉴얼|메뉴얼|설명서)", query):
        purpose = "maintenance"
    elif re.search(r"(?:장비|기계)\s*(?:매뉴얼|메뉴얼|설명서|파라미터)", query):
        group, purpose = "manual", "any"
    elif re.search(r"파라미터|파라메[터타]|매개변수|parameter", query, re.I):
        group, purpose = "controller", "parameter"
    elif re.search(r"조작|운전\s*순서", query):
        purpose = "operation"
    else:
        purpose = None
    filenames = [doc["filename"] for doc in docs.get(group, []) if isinstance(doc, dict)
                 and doc.get("manual_type") and purpose in ("any", doc["manual_type"])]
    label = "컨트롤러" if group == "controller" else "장비"
    if purpose == "parameter":
        label += " 파라미터"
    return filenames, label, purpose


def scope_note(machine, label):
    return (f"{machine['machine_name']} ({machine['machine_controller']} {machine['machine_ver']}) "
            f"{label} 매뉴얼 기준임을 밝히고, 본문이 뒷받침하는 내용만 인용하세요.")


def read_parameter_pages(items, filenames, factory_id):
    # Indexed tables and illustrations can omit the bit number or the conditions beside them.
    import pymupdf
    from app.factories.machines import DATA_ROOT
    for filename in filenames:
        path = DATA_ROOT / factory_id / "inputs/originPDF/controller" / Path(filename).name
        if not path.is_file():
            continue
        with pymupdf.open(path) as pdf:
            for hit in items:
                meta = hit.metadata
                page = re.fullmatch(r"(\d+)(?:-\1)?", str(meta.get("page_range", "")))
                if meta.get("source_doc_name") != path.stem or not page or not 1 <= int(page[1]) <= len(pdf):
                    continue
                body = pdf[int(page[1]) - 1].get_text(sort=True).strip()
                if body:
                    hit.text = body
                    hit.metadata = {**meta, "container_type": "texts", "asset_path": "", "context_scope": "pdf_page"}
