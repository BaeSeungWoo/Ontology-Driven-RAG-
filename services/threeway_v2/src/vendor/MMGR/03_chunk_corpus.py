#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import unicodedata
from pathlib import Path
from typing import Any


MAIN_DIR = Path(__file__).resolve().parent
DEFAULT_INPUT_DIR = MAIN_DIR / "outputs/text_only"
DEFAULT_OUTPUT_JSON = MAIN_DIR / "outputs/corpus/corpus_chunks.json"
DEFAULT_PROVENANCE_JSON = MAIN_DIR / "outputs/corpus/corpus_chunks_provenance.json"
DEFAULT_STATS_JSON = MAIN_DIR / "outputs/corpus/corpus_chunks_stats.json"

DEFAULT_CORPUS_NAME = "corpus"
CHUNK_TOKEN_SIZE = 256
CHUNK_OVERLAP_TOKEN_SIZE = 32
MIN_CHUNK_TOKENS = 80


def get_tokenizer():
    try:
        import tiktoken
    except ImportError as exc:
        raise RuntimeError("Install tiktoken to run token-based chunking.") from exc
    enc = tiktoken.get_encoding("cl100k_base")
    return enc.encode, enc.decode, "cl100k_base"


def load_json_array(path: Path) -> list[dict[str, Any]]:
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError(f"{path}: expected JSON array, got {type(data).__name__}")
    return [row for row in data if isinstance(row, dict)]


def normalize_text(text: Any) -> str:
    text = unicodedata.normalize("NFKC", str(text))
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u00a0", " ").replace("\u3000", " ")
    text = text.replace("\u200b", "").replace("\ufeff", "")
    text = text.replace("\u2010", "-").replace("\u2011", "-")
    text = text.replace("\u2012", "-").replace("\u2013", "-")
    text = text.replace("\u2014", "-").replace("\u2212", "-")
    text = text.replace("\u2018", "'").replace("\u2019", "'")
    text = text.replace("\u201c", '"').replace("\u201d", '"')
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", text)
    text = re.sub(r"[ \t\f\v]{2,}", " ", text)
    text = re.sub(r"\n[ \t]+", "\n", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def normalize_title_segment(segment: str) -> str:
    segment = normalize_text(segment)
    match = re.match(r"^([1-9]\d?)\s+(.{2,})$", segment)
    if match:
        return f"{match.group(1)}. {match.group(2).strip()}"
    return segment


def normalize_title(title: Any, source_doc: str) -> str:
    parts = [normalize_title_segment(part) for part in str(title).split(" > ") if part.strip()]
    title = " > ".join(parts) if parts else source_doc
    if not title.startswith(f"{source_doc} > "):
        title = f"{source_doc} > {title}"
    return title


def source_doc_for(path: Path, rows: list[dict[str, Any]]) -> str:
    for row in rows:
        source = row.get("metadata", {}).get("source", {})
        if isinstance(source, dict):
            doc_name = normalize_text(source.get("doc_name", ""))
            if doc_name:
                return doc_name
    return path.stem


def row_title(row: dict[str, Any], source_doc: str) -> str:
    section = row.get("metadata", {}).get("section", {})
    title = section.get("title", "") if isinstance(section, dict) else ""
    return normalize_title(title, source_doc)


def row_pages(row: dict[str, Any]) -> dict[str, Any]:
    pages = row.get("metadata", {}).get("pages", {})
    return pages if isinstance(pages, dict) else {}


def page_tuple(pages: dict[str, Any]) -> tuple[int, int] | None:
    try:
        start = int(pages.get("start"))
        end = int(pages.get("end"))
    except Exception:
        return None
    return (min(start, end), max(start, end))


def merge_pages(page_ranges: list[tuple[int, int] | None]) -> dict[str, Any]:
    valid = [item for item in page_ranges if item is not None]
    if not valid:
        return {"start": None, "end": None, "range": ""}
    start = min(item[0] for item in valid)
    end = max(item[1] for item in valid)
    return {"start": start, "end": end, "range": str(start) if start == end else f"{start}-{end}"}


def group_consecutive_sections(rows: list[dict[str, Any]], source_doc: str) -> list[tuple[str, list[dict[str, Any]]]]:
    groups: list[tuple[str, list[dict[str, Any]]]] = []
    current_title = ""
    current_rows: list[dict[str, Any]] = []

    for row in rows:
        title = row_title(row, source_doc)
        if not current_rows:
            current_title = title
            current_rows = [row]
            continue
        if title == current_title:
            current_rows.append(row)
            continue
        groups.append((current_title, current_rows))
        current_title = title
        current_rows = [row]

    if current_rows:
        groups.append((current_title, current_rows))
    return groups


def split_ranges(num_tokens: int) -> list[tuple[int, int]]:
    if num_tokens <= 0:
        return []
    if num_tokens <= CHUNK_TOKEN_SIZE:
        return [(0, num_tokens)]

    stride = CHUNK_TOKEN_SIZE - CHUNK_OVERLAP_TOKEN_SIZE
    ranges: list[tuple[int, int]] = []
    start = 0
    while start < num_tokens:
        end = min(start + CHUNK_TOKEN_SIZE, num_tokens)
        ranges.append((start, end))
        if end == num_tokens:
            break
        start += stride

    if len(ranges) >= 2:
        last_start, last_end = ranges[-1]
        if last_end - last_start < MIN_CHUNK_TOKENS:
            prev_start, _ = ranges[-2]
            ranges[-2] = (prev_start, last_end)
            ranges.pop()
    return ranges


def build_section_chunks(
    title: str,
    rows: list[dict[str, Any]],
    source_doc: str,
    corpus_name: str,
    encode,
    decode,
) -> list[dict[str, Any]]:
    row_texts = [normalize_text(row.get("text", "")) for row in rows]
    indexed_rows = [(row, text) for row, text in zip(rows, row_texts) if text]
    if not indexed_rows:
        return []

    section_text = "\n\n".join(text for _, text in indexed_rows)
    tokens = encode(section_text)
    if not tokens:
        return []

    separator_tokens = encode("\n\n")
    row_spans: list[dict[str, Any]] = []
    cursor = 0
    for index, (row, text) in enumerate(indexed_rows):
        row_tokens = encode(text)
        start = cursor
        end = start + len(row_tokens)
        row_spans.append(
            {
                "start": start,
                "end": end,
                "pages": page_tuple(row_pages(row)),
                "chunk_id": row.get("chunk_id"),
            }
        )
        cursor = end
        if index != len(indexed_rows) - 1:
            cursor += len(separator_tokens)

    chunks: list[dict[str, Any]] = []
    for token_start, token_end in split_ranges(len(tokens)):
        text = normalize_text(decode(tokens[token_start:token_end]))
        if not text:
            continue

        overlapping = [
            span
            for span in row_spans
            if span["start"] < token_end and span["end"] > token_start
        ]
        chunks.append(
            {
                "title": title,
                "text": text,
                "pages": merge_pages([span["pages"] for span in overlapping]),
                "corpus_name": corpus_name,
                "source_doc": source_doc,
                "source_chunk_ids": [
                    span["chunk_id"] for span in overlapping if span.get("chunk_id")
                ],
            }
        )
    return chunks


def summarize(passages: list[dict[str, Any]], encode) -> dict[str, Any]:
    lengths = [len(encode(row["text"])) for row in passages]
    if not lengths:
        return {"n": 0}
    sorted_lengths = sorted(lengths)

    def percentile(q: float) -> int:
        return sorted_lengths[round((len(sorted_lengths) - 1) * q)]

    return {
        "n": len(lengths),
        "avg_tokens": round(statistics.mean(lengths), 2),
        "min_tokens": min(lengths),
        "p50_tokens": percentile(0.50),
        "p90_tokens": percentile(0.90),
        "max_tokens": max(lengths),
        "chunks_below_min_tokens": sum(1 for length in lengths if length < MIN_CHUNK_TOKENS),
    }


def write_json(data: Any, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Build fixed-token multi-document chunks.")
    parser.add_argument("--input-dir", type=Path, default=DEFAULT_INPUT_DIR)
    parser.add_argument("--output-json", type=Path, default=DEFAULT_OUTPUT_JSON)
    parser.add_argument("--provenance-json", type=Path, default=DEFAULT_PROVENANCE_JSON)
    parser.add_argument("--stats-json", type=Path, default=DEFAULT_STATS_JSON)
    parser.add_argument("--corpus-name", default=DEFAULT_CORPUS_NAME)
    return parser


def main() -> int:
    args = build_arg_parser().parse_args()
    encode, decode, tokenizer_name = get_tokenizer()

    input_paths = sorted(args.input_dir.glob("*.json"))
    if not input_paths:
        print(f"No JSON files found in {args.input_dir}", file=sys.stderr)
        return 1

    passages: list[dict[str, Any]] = []
    doc_summaries: list[dict[str, Any]] = []

    for path in input_paths:
        rows = [row for row in load_json_array(path) if normalize_text(row.get("text", ""))]
        source_doc = source_doc_for(path, rows)
        section_groups = group_consecutive_sections(rows, source_doc)

        doc_passages: list[dict[str, Any]] = []
        for title, section_rows in section_groups:
            doc_passages.extend(
                build_section_chunks(
                    title,
                    section_rows,
                    source_doc,
                    args.corpus_name,
                    encode,
                    decode,
                )
            )

        passages.extend(doc_passages)
        doc_summaries.append(
            {
                "input": str(path),
                "source_doc": source_doc,
                "input_rows": len(rows),
                "sections": len(section_groups),
                "chunks": len(doc_passages),
            }
        )
        print(f"[ok] {path} -> {len(doc_passages)} chunks")

    provenance = []
    for index, passage in enumerate(passages):
        pages = passage.get("pages", {})
        provenance.append(
            {
                "doc_index": index,
                "corpus_name": passage.get("corpus_name", args.corpus_name),
                "source_doc": passage.get("source_doc", ""),
                "title": passage.get("title", ""),
                "pages": pages,
                "page_range": pages.get("range", "") if isinstance(pages, dict) else "",
                "source_chunk_ids": passage.get("source_chunk_ids", []),
            }
        )

    stats = {
        "input_dir": str(args.input_dir),
        "output_json": str(args.output_json),
        "provenance_json": str(args.provenance_json),
        "corpus_name": args.corpus_name,
        "tokenizer": tokenizer_name,
        "chunk_token_size": CHUNK_TOKEN_SIZE,
        "chunk_overlap_token_size": CHUNK_OVERLAP_TOKEN_SIZE,
        "min_chunk_tokens": MIN_CHUNK_TOKENS,
        "documents": doc_summaries,
        "summary": summarize(passages, encode),
    }

    write_json(passages, args.output_json)
    write_json(provenance, args.provenance_json)
    write_json(stats, args.stats_json)

    print(json.dumps(stats["summary"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
