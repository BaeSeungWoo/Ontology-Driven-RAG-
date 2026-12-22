"""Connect 3way citation chunks to the current machine's original PDF files."""

import re
import unicodedata

from app.core.threeway_pdf_pages import locate_evidence_pages


def pdf_name_key(name):
    return unicodedata.normalize("NFC", name.strip()).casefold().removesuffix(".pdf").rstrip()


def original_pdf_path(asset_root, factory, selector, source_name):
    """Accept only a manual/controller PDF below the selected factory's originals."""
    if not isinstance(selector, str) or any(char in selector for char in ("\\", ":", "\x00")):
        return None
    group, _, filename = selector.partition("/")
    if (group not in {"manual", "controller"} or "/" in filename or not filename.lower().endswith(".pdf")
            or pdf_name_key(filename) != pdf_name_key(source_name)):
        return None
    root = (asset_root / factory / "inputs/originPDF").resolve()
    path = (root / group / filename).resolve()
    if (root.is_relative_to((asset_root / factory).resolve()) and path.is_relative_to(root)
            and path.is_relative_to(asset_root.resolve()) and path.is_file()):
        return path
    return None


def registered_pdf_sources(asset_root, factory, machine):
    groups = machine.get("document")
    if not isinstance(groups, dict):
        return {}
    sources = {}
    for group in ("manual", "controller"):
        entries = groups.get(group) or []
        names = [entry.get("filename") if isinstance(entry, dict) else entry for entry in entries]
        names = {pdf_name_key(name) for name in names if isinstance(name, str) and name.lower().endswith(".pdf")}
        folder = asset_root / factory / "inputs/originPDF" / group
        if not names or not folder.is_dir():
            continue
        for file in folder.iterdir():
            key = pdf_name_key(file.name)
            if key not in names:
                continue
            selector = f"{group}/{file.name}"
            path = original_pdf_path(asset_root, factory, selector, file.name)
            if path is not None:
                sources[key] = None if key in sources else (selector, path)
    return sources


def update_citation_pages(metadata, answer, sources):
    cited = set(re.findall(r"\[chunk:(\d+)\]", answer or "", re.IGNORECASE))
    verified = {}
    for group in ("chunks", "used_chunks"):
        for chunk in metadata.get(group) or []:
            meta = chunk.get("metadata") if isinstance(chunk, dict) else None
            name = meta.get("source_doc_name") if isinstance(meta, dict) else None
            if not isinstance(name, str):
                continue
            source = sources.get(pdf_name_key(name))
            if source:
                meta["source_pdf_path"] = source[0]
            else:
                meta.pop("source_pdf_path", None)
            if str(chunk.get("index")) not in cited:
                continue
            hint = meta.get("indexed_page_range") or meta.get("page_range")
            if not hint and isinstance(meta.get("pages"), dict):
                hint = meta["pages"].get("range")
            if not isinstance(hint, str) or not hint:
                meta["page_verified"] = False
                continue
            meta["indexed_page_range"] = hint
            text = chunk.get("document")
            actual = None
            if source and isinstance(text, str) and text.strip():
                key = (source[1], text, hint)
                if key not in verified:
                    verified[key] = locate_evidence_pages(*key)
                actual = verified[key]
            meta["page_range"] = actual or hint
            meta["page_verified"] = actual is not None
