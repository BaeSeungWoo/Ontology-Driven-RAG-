import re
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from app.core.threeway_citation_sources import original_pdf_path
from app.factories.machines import request_factory

documentRouter = APIRouter(prefix="/api/documents", tags=["documents"])

DEFAULT_ASSET_ROOT = Path(__file__).resolve().parents[3] / "pipeline" / "data"


def _normalize_doc_name(value: str) -> str:
    return re.sub(r"[^0-9a-z]+", "", value.lower())


def _first_page(page_range: str | None) -> int | None:
    if not page_range:
        return None

    match = re.search(r"\d+", page_range)
    if not match:
        return None

    return int(match.group(0))


def _asset_url(pdf_path: Path, asset_root: Path, page: int | None) -> str:
    relative_path = pdf_path.relative_to(asset_root)
    encoded_path = "/".join(quote(part) for part in relative_path.parts)
    url = f"/assets/{encoded_path}"
    return f"{url}#page={page}" if page is not None else url


def _find_pdf(source_doc_name: str, asset_root: Path) -> Path:
    source_name = source_doc_name.strip().casefold()
    if not source_name:
        raise HTTPException(status_code=400, detail="source_doc_name is required.")

    pdf_paths = sorted(
        path
        for path in asset_root.rglob("*")
        if path.is_file() and path.suffix.lower() == ".pdf"
    )

    for path in pdf_paths:
        if source_name in (path.stem.casefold(), path.name.casefold()):
            return path

    normalized_source = _normalize_doc_name(source_doc_name)
    if not normalized_source:
        raise HTTPException(status_code=404, detail="PDF document not found.")
    exact_matches = [
        path for path in pdf_paths if _normalize_doc_name(path.stem) == normalized_source
    ]
    contains_matches = [
        path
        for path in pdf_paths
        if _normalize_doc_name(path.stem) in normalized_source
        or normalized_source in _normalize_doc_name(path.stem)
    ]

    matched_path = (exact_matches or contains_matches or [None])[0]
    if matched_path is None:
        raise HTTPException(status_code=404, detail="PDF document not found.")
    return matched_path


def resolve_pdf_document(
    source_doc_name: str,
    page_range: str | None = None,
    asset_root: Path = DEFAULT_ASSET_ROOT,
) -> dict:
    matched_path = _find_pdf(source_doc_name, asset_root)

    page = _first_page(page_range)
    return {
        "document_name": matched_path.name,
        "asset_url": _asset_url(matched_path, asset_root, page),
        "page": page,
    }


@documentRouter.get("/resolve")
def resolve_document(
    request: Request,
    source_doc_name: str,
    page_range: str | None = None,
    source_pdf_path: str | None = None,
):
    asset_root = Path(getattr(request.app.state, "asset_root", DEFAULT_ASSET_ROOT))
    factory = request_factory(request)
    pdf_root = asset_root / factory
    if factory != "yunam_origin":
        pdf_root = pdf_root / "inputs/originPDF"
    if source_pdf_path is not None:
        matched_path = original_pdf_path(asset_root, factory, source_pdf_path, source_doc_name)
        if matched_path is None:
            raise HTTPException(404, "해당 공장의 원본 PDF 경로를 확인할 수 없습니다.")
    else:
        matched_path = _find_pdf(source_doc_name, pdf_root)
    page = _first_page(page_range)
    return {"document_name": matched_path.name,
            "asset_url": _asset_url(matched_path, asset_root, page), "page": page}
