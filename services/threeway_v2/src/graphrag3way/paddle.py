"""PaddleOCR (PP-StructureV3) page results -> the three inputs of `index`.

Use when Docling output is not available (e.g. scanned PDFs already processed with PaddleOCR).

    in : <ocr_dir>/*_<page index>_res.json     one file per page, 0-based index, `parsing_res_list` blocks
    out: <out>/struct/<doc>.jsonl              one row per text block / table, with section path and page
         <out>/extract/<doc>.json              DoclingDocument-shaped JSON: texts, tables (cells), pages
         <out>/asset/<doc>/tables/<n>.md       table n as markdown
"""
from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from pathlib import Path

from .io import write_json, write_jsonl

TEXT_LABELS = {"text", "content", "reference_content", "figure_title", "vision_footnote", "display_formula",
               "algorithm", "aside_text", "vertical_text", "chart", "abstract"}
TITLE_LABELS = {"paragraph_title", "doc_title"}
SKIP_LABELS = {"header", "footer", "number", "header_image", "footer_image", "image", "seal", "inline_formula"}
# Boxed notices are printed like headings but are not sections (OCR reads the warning triangle as "A").
NOTICE = re.compile(r"^[\W_]*[A-Za-z]?[\W_]*(경\s*고|주\s*의|위\s*험|참\s*고|유\s*의|알\s*림|warning|caution|danger|note|notice)[\W_]*$", re.I)
LABEL = re.compile(r"^[\[【<(][^\]】>)]{1,12}[\]】>)]$")          # "[원인]", "【조치】": field labels inside a record
CAPTION = re.compile(r"^\s*(표|table|tab\.)\s*[\d.\-]*", re.I)


def heading_level(text: str, label: str) -> int | None:
    """1 = part/chapter ... 5 = sub-heading. None = not a section heading."""
    t = text.strip()
    if not t or NOTICE.match(re.sub(r"\$[^$]*\$", "", t)) or LABEL.match(t):
        return None
    if label == "doc_title" or re.match(r"^(part|chapter)\s*\d+|^제\s*\d+\s*[장편부]", t, re.I):
        return 1
    m = re.match(r"^(\d+(?:\.\d+)*)\s*[.)]?\s*\S", t)
    if m and not re.match(r"^\d+\s*[)]", t):
        return min(1 + m.group(1).count(".") + 1, 4)       # "3." -> 2, "3.1" -> 3, "3.1.2" -> 4
    return 5


class _Table(HTMLParser):
    """HTML table -> grid of cell dicts, honouring rowspan / colspan."""

    def __init__(self):
        super().__init__()
        self.rows: list[list[tuple[str, int, int, bool]]] = []
        self._cell: list[str] | None = None
        self._span = (1, 1, False)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "tr":
            self.rows.append([])
        elif tag in ("td", "th"):
            self._cell = []
            self._span = (int(a.get("rowspan") or 1), int(a.get("colspan") or 1), tag == "th")
        elif tag == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None:
            if not self.rows:
                self.rows.append([])
            self.rows[-1].append((re.sub(r"\s+", " ", "".join(self._cell)).strip(), *self._span))
            self._cell = None


def parse_table(html: str) -> tuple[list[dict], int, int]:
    """Returns (docling table_cells, num_rows, num_cols). The first row is the column header."""
    p = _Table()
    p.feed(html)
    cells, taken = [], set()
    for r, row in enumerate(p.rows):
        c = 0
        for text, rs, cs, _th in row:
            while (r, c) in taken:
                c += 1
            for dr in range(rs):
                for dc in range(cs):
                    taken.add((r + dr, c + dc))
            cells.append({"text": text, "start_row_offset_idx": r, "end_row_offset_idx": r + rs,
                          "start_col_offset_idx": c, "end_col_offset_idx": c + cs,
                          "column_header": r == 0, "row_header": False, "row_section": False})
            c += cs
    n_rows = max((c["end_row_offset_idx"] for c in cells), default=0)
    n_cols = max((c["end_col_offset_idx"] for c in cells), default=0)
    return cells, n_rows, n_cols


def to_markdown(cells: list[dict], n_rows: int, n_cols: int) -> str:
    grid = [["" for _ in range(n_cols)] for _ in range(n_rows)]
    for c in cells:
        for r in range(c["start_row_offset_idx"], c["end_row_offset_idx"]):
            for k in range(c["start_col_offset_idx"], c["end_col_offset_idx"]):
                grid[r][k] = c["text"].replace("|", "/")
    lines = ["| " + " | ".join(row) + " |" for row in grid]
    return "\n".join(lines[:1] + ["| " + " | ".join(["---"] * n_cols) + " |"] + lines[1:]) if lines else ""


def _bbox(b, height: float) -> dict:
    x0, y0, x1, y1 = json.loads(b) if isinstance(b, str) else b
    return {"l": x0, "t": height - y0, "r": x1, "b": height - y1, "coord_origin": "BOTTOMLEFT"}   # Docling origin


def reading_order(blocks: list[dict]) -> list[dict]:
    """PP-StructureV3 numbers text blocks (`block_order`) but not tables and images; the list itself is in layout
    order. An unnumbered block goes right after the numbered block that precedes it in the list."""
    keyed, last = [], -1.0
    for i, b in enumerate(blocks):
        o = str(b.get("block_order"))
        if o.isdigit():
            last = float(o)
            keyed.append((last, 0, i, b))
        else:
            keyed.append((last, 1, i, b))
    return [b for *_, b in sorted(keyed, key=lambda k: k[:3])]


def record_line(cells: list[dict], n_rows: int, n_cols: int) -> str | None:
    """A header + one-row table printed above a block of text (an alarm entry, an M-code) is that block's title:
    `Address A0004.0 | Symbol 2033 | Alarm 2033 AIR PRESSURE DOWN | MC Status C`. Anything else -> None."""
    if n_rows != 2 or not 2 <= n_cols <= 6:
        return None
    head = {c["start_col_offset_idx"]: c["text"] for c in cells if c["start_row_offset_idx"] == 0}
    vals = {c["start_col_offset_idx"]: c["text"] for c in cells if c["start_row_offset_idx"] == 1}
    line = " | ".join(f"{head.get(k, '')} {vals[k]}".strip() for k in sorted(vals) if vals[k])
    return re.sub(r"\s+", " ", line) if 0 < len(line) <= 300 and len(vals) >= 2 else None


def _grid(table: dict) -> list[list[str]]:
    d = table["data"]
    g = [["" for _ in range(d["num_cols"])] for _ in range(d["num_rows"])]
    for c in d["table_cells"]:
        g[c["start_row_offset_idx"]][c["start_col_offset_idx"]] = c["text"]
    return g


def bom_rows(tables: list[dict], per_chunk: int = 4) -> list[tuple[int, str]]:
    """Parts-list (BOM) tables -> (page, text) chunks that can be found by a part's name.

    A parts book is tables only, every table with the same header, so neither the schema embedding nor the page
    text can tell them apart. Each chunk here is a few rows of one assembly, prefixed with what the table itself
    does not say on that row: the unit (from the one-row key/value table above it) and the assembly chain
    (resolved through the `Parent` column). Tables without `Parent` and `Part No.` columns are left alone.
    """
    col = lambda head, pat: next((i for i, h in enumerate(head) if re.search(pat, h, re.I)), None)   # noqa: E731
    grids = [(t["prov"][0]["page_no"], _grid(t)) for t in tables]
    name, parent = {}, {}                                   # part no -> description / parent part no
    for _, g in grids:
        if g and (pc := col(g[0], r"part\s*no")) is not None and (qc := col(g[0], r"parent")) is not None:
            dc = col(g[0], r"desc")
            for r in g[1:]:
                if r[pc]:
                    name.setdefault(r[pc], r[dc] if dc is not None else "")
                    parent.setdefault(r[pc], r[qc])

    def chain(no: str) -> str:
        out = []
        while no and no not in [x for x, _ in out] and len(out) < 4:
            out.append((no, name.get(no, "")))
            no = parent.get(no, "")
        return " > ".join(f"{d} ({n})" if d else n for n, d in reversed(out))

    chunks, unit = [], ""
    for page, g in grids:
        if len([r for r in g if any(r)]) == 1 and len(g[0]) % 2 == 0:          # key | value | key | value ...
            kv = [(g[0][i], g[0][i + 1]) for i in range(0, len(g[0]), 2)]
            unit = "; ".join(f"{k}: {v}" for k, v in kv if v and not re.fullmatch(r"page", k, re.I))
            continue
        if not g or (pc := col(g[0], r"part\s*no")) is None or (qc := col(g[0], r"parent")) is None:
            continue
        groups: dict[str, list[str]] = {}
        for r in g[1:]:
            cells = [f"{h} {v}" for h, v in zip(g[0], r) if v and h and not re.search(r"parent|^lv$", h, re.I)]
            if cells:
                groups.setdefault(r[qc], []).append(" | ".join(cells))
        for par, lines in groups.items():
            head = f"Parts list. {unit}. Assembly: {chain(par) or 'not printed'}"
            chunks += [(page, head + "\n" + "\n".join(lines[i:i + per_chunk])) for i in range(0, len(lines), per_chunk)]
    return chunks


def convert(ocr_dir: Path, out: Path, doc_name: str, bom: bool = False, records: bool = False) -> dict:
    """Convert one document. `doc_name` becomes the file stem and the root of every section path.
    `bom`: also write parts-list rows as text chunks (see `bom_rows`).
    `records`: a one-row table opens a section of its own and is repeated as text (see `record_line`), so that
    the text under it (cause, remedy) is chunked per entry and carries the entry's number and name."""
    pages = sorted(((int(re.search(r"_(\d+)_res\.json$", f.name).group(1)), f)
                    for f in Path(ocr_dir).iterdir() if f.name.endswith("_res.json")))
    slug = re.sub(r"[^a-z0-9]+", "-", doc_name.lower()).strip("-") or "doc"
    rows, texts, tables, page_meta, n_rec = [], [], [], {}, 0
    stack: list[tuple[int, str]] = []                       # open headings (level, text)
    table_dir = out / "asset" / doc_name / "tables"
    table_dir.mkdir(parents=True, exist_ok=True)

    def section():
        return {"title": " > ".join(t for _, t in stack), "level": str(stack[-1][0] if stack else 0)}

    def text_row(text, page):
        rows.append({"chunk_id": f"{slug}:texts:no-asset:{len(rows) + 1:05d}", "text": text,
                     "metadata": {"source": {"doc_name": doc_name}, "section": section(),
                                  "pages": {"range": f"{page}-{page}"},
                                  "container": {"type": "texts", "asset_path": None}}})

    for idx, f in pages:
        r = json.loads(f.read_text(encoding="utf-8"))
        page, height = idx + 1, float(r.get("height") or 0)
        page_meta[str(page)] = {"page_no": page, "size": {"width": float(r.get("width") or 0), "height": height}}
        blocks = r.get("parsing_res_list") or []
        prev_text = ""
        for b in reading_order(blocks):
            label, content = b.get("block_label"), (b.get("block_content") or "").strip()
            prov = [{"page_no": page, "bbox": _bbox(b["block_bbox"], height)}]
            if label in ("header", "footer", "number"):
                if content:
                    texts.append({"self_ref": f"#/texts/{len(texts)}", "text": content, "prov": prov,
                                  "label": "page_footer" if label != "header" else "page_header"})
                continue
            if label in SKIP_LABELS or not content:
                continue
            if label == "table":
                cells, n_rows, n_cols = parse_table(content)
                if not cells:
                    continue
                n = len(tables)
                caption = []
                if CAPTION.match(prev_text) and texts:
                    caption = [{"$ref": texts[-1]["self_ref"]}]
                tables.append({"self_ref": f"#/tables/{n}", "label": "table", "prov": prov, "captions": caption,
                               "data": {"num_rows": n_rows, "num_cols": n_cols, "table_cells": cells}})
                md = to_markdown(cells, n_rows, n_cols)
                (table_dir / f"{n}.md").write_text(md + "\n", encoding="utf-8")
                rec = record_line(cells, n_rows, n_cols) if records else None
                if rec:
                    while stack and stack[-1][0] >= 5:
                        stack.pop()
                    stack.append((5, rec[:120]))
                    n_rec += 1
                rows.append({"chunk_id": f"{slug}:tables:{n}:{len(rows) + 1:05d}", "text": md,
                             "metadata": {"source": {"doc_name": doc_name}, "section": section(),
                                          "pages": {"range": f"{page}-{page}"},
                                          "container": {"type": "tables",
                                                        "asset_path": f"asset/{doc_name}/tables/{n}.md"}}})
                if rec:
                    text_row(rec, page)
                prev_text = ""
                continue
            level = heading_level(content, label) if label in TITLE_LABELS else None
            if level is not None:
                while stack and stack[-1][0] >= level:
                    stack.pop()
                stack.append((level, re.sub(r"\s+", " ", content)[:120]))
            texts.append({"self_ref": f"#/texts/{len(texts)}", "text": content, "prov": prov,
                          "label": "section_header" if level is not None else "text"})
            text_row(content, page)
            prev_text = content

    n_bom = 0
    if bom:
        stack.clear()
        stack.append((1, "Parts list rows"))
        for page, text in bom_rows(tables):
            text_row(text, page)
            n_bom += 1
    write_jsonl(out / "struct" / f"{doc_name}.jsonl", rows)
    write_json(out / "extract" / f"{doc_name}.json",
               {"schema_name": "DoclingDocument", "version": "paddleocr-converted", "name": doc_name,
                "texts": texts, "tables": tables, "pictures": [], "pages": page_meta})
    return {"doc": doc_name, "pages": len(pages), "text_rows": sum(r["metadata"]["container"]["type"] == "texts" for r in rows),
            "tables": len(tables), "tables_with_caption": sum(bool(t["captions"]) for t in tables),
            "headings": sum(t["label"] == "section_header" for t in texts), "bom_chunks": n_bom, "records": n_rec}
