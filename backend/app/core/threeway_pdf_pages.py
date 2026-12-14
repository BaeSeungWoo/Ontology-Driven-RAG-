"""Locate a retrieved excerpt in the text of its registered original PDF."""

from collections import Counter
from functools import lru_cache
from pathlib import Path
import re
from threading import Lock
import unicodedata

import pymupdf


_PDF_LOCK = Lock()
_BLOCK_SIZE = 8
# A few legacy Docling source rows cover up to twelve physical pages.
_SEARCH_MARGINS = (6, 16)
_GRAM_SIZE = 10
_AMBIGUOUS = object()


def _compact(text):
    # OCR inserts whitespace inside Korean words and uses full-width punctuation.
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).casefold())


@lru_cache(maxsize=128)
def _page_block(file_key, block):
    first = block * _BLOCK_SIZE
    # PyMuPDF requires that simultaneous requests do not operate on it in parallel.
    with _PDF_LOCK, pymupdf.open(file_key[0]) as pdf:
        count = len(pdf)
        pages = tuple(pdf[i].get_text(sort=True) for i in range(first, min(count, first + _BLOCK_SIZE)))
    return count, pages


def _match_pages(text, pages):
    pages = {number: _compact(content) for number, content in pages.items()}
    # Short excerpts must appear verbatim. A repeated heading cannot identify a page.
    if len(text) < 24:
        exact = [page for page, content in pages.items() if text in content]
        if len(exact) > 1:
            return _AMBIGUOUS
        return str(exact[0]) if exact else None

    # Sample across long tables, keeping positions so split excerpts retain reading order.
    positions = {}
    for index in range(0, len(text) - _GRAM_SIZE + 1, max(1, len(text) // 512)):
        positions.setdefault(text[index:index + _GRAM_SIZE], index)
    if len(positions) < 8:
        return None
    matches = {page: {gram for gram in positions if gram in content} for page, content in pages.items()}
    frequency = Counter(gram for hits in matches.values() for gram in hits)
    # Repeated table headers and data-unit lines contribute less than specific statements.
    weights = {gram: 1 / max(1, frequency[gram]) for gram in positions}
    total = sum(weights.values())

    def share(grams):
        return sum(weights[gram] for gram in grams) / total

    candidates = []
    last_page = max(pages)
    for start in pages:
        covered = set()
        group = []
        for end in range(start, last_page + 1):
            hits = matches[end]
            # Every extra page needs a meaningful piece of the excerpt of its own.
            if share(hits - covered) < 0.12:
                break
            group.append(hits)
            covered.update(hits)
            score = share(covered)
            if score < 0.58 or len(covered) < 0.55 * len(positions):
                continue
            if len(group) > 1:
                counts = Counter(gram for part in group for gram in part)
                exclusive = [{gram for gram in part if counts[gram] == 1} for part in group]
                if any(share(part) < 0.12 for part in exclusive):
                    continue
                centers = [sum(positions[g] for g in part) / len(part) for part in exclusive]
                if any(left >= right for left, right in zip(centers, centers[1:])):
                    continue
            candidates.append((score, start, end))

    candidates.sort(reverse=True)
    if not candidates:
        return None
    score, first, last = candidates[0]
    if len(candidates) > 1 and score - candidates[1][0] < 0.10:
        return _AMBIGUOUS
    return str(first) if first == last else f"{first}-{last}"


def _printed_row(line):
    return "".join(unicodedata.normalize("NFKC", line).casefold().split()).replace("|", "")


def _table_rows(excerpt):
    # The worker serializes a generated caption, then the column headings, then data.
    rows = []
    for line in excerpt.splitlines()[2:]:
        cells = [cell.strip() for cell in line.split("|") if cell.strip()]
        if not cells or all(re.fullmatch(r"#\s*\d+", cell) for cell in cells):
            continue  # Several bit-assignment tables have a second, repeated header.
        row = _printed_row(line)
        if len(_compact(row)) >= (6 if len(cells) > 1 else 12):
            rows.append(row)
    return tuple(rows)


def _match_table(rows, pages):
    # Compare complete printed rows. Individual numbers or column labels recur throughout manuals.
    locations = {row: set() for row in rows}
    for number, content in pages.items():
        printed = [_printed_row(line) for line in content.splitlines() if line.strip()]
        for row in locations.keys() & set(printed):
            locations[row].add(number)
    # A continuation can be on the same page or the next. All substantive rows must be present.
    spans = {(p, p) for p in locations[rows[0]]}
    for row in rows[1:]:
        spans = {(start, p) for start, end in spans for p in (end, end + 1) if p in locations[row]}
    if not spans:
        return None
    # If all rows fit on one page, a neighbouring page with a repeated row is unnecessary.
    minimal = [(a, b) for a, b in spans if not any(a <= x <= y <= b and (x, y) != (a, b) for x, y in spans)]
    if len(minimal) != 1:
        return _AMBIGUOUS
    first, last = minimal[0]
    return str(first) if first == last else f"{first}-{last}"


@lru_cache(maxsize=512)
def _locate(file_key, text, rows, start, end):
    count, _ = _page_block(file_key, (start - 1) // _BLOCK_SIZE)
    if end > count:
        return None
    for margin in _SEARCH_MARGINS:
        first, last = max(1, start - margin), min(count, end + margin)
        pages = {}
        for block in range((first - 1) // _BLOCK_SIZE, (last - 1) // _BLOCK_SIZE + 1):
            _, contents = _page_block(file_key, block)
            pages.update((number, value) for number, value in enumerate(contents, block * _BLOCK_SIZE + 1)
                         if first <= number <= last)
        result = _match_table(rows, pages) if rows else _match_pages(text, pages)
        if result is _AMBIGUOUS:
            return None
        if result or (first == 1 and last == count):
            return result
    return None


def locate_evidence_pages(pdf_path: Path, excerpt: str, page_range: str) -> str | None:
    """Return a confidently matched one-based physical page or span, else None."""
    match = re.fullmatch(r"\s*([0-9]+)(?:\s*[-–~]\s*([0-9]+))?\s*", page_range or "")
    if not match or not excerpt:
        return None
    is_table = excerpt.lstrip().startswith("Table:")
    rows = _table_rows(excerpt.lstrip()) if is_table else ()
    text = "" if is_table else _compact(excerpt)
    if not rows and len(text) < 12:
        return None
    try:
        start, end = int(match[1]), int(match[2] or match[1])
        if start < 1 or end < start:
            return None
        path = Path(pdf_path).resolve()
        stat = path.stat()
        return _locate((str(path), stat.st_mtime_ns, stat.st_size), text, rows, start, end)
    except (OSError, RuntimeError, ValueError):
        return None
