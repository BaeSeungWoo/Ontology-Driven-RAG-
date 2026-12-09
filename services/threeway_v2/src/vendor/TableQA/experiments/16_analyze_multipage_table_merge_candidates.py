#!/usr/bin/env python3

from __future__ import annotations

import argparse
import csv
import json
import re
import unicodedata
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any


MAIN_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = MAIN_DIR.parent
DEFAULT_TABLES_JSONL = (
    MAIN_DIR / "outputs/caption_context_experiments/C5/final_tables.jsonl"
)
DEFAULT_DOCLING_DIR = REPO_DIR / "downloads/multidoc/docling_original"
DEFAULT_STRUCT_DIR = REPO_DIR / "MMGR/input/struct"
DEFAULT_OUTPUT_DIR = MAIN_DIR / "outputs/multipage_table_merge_analysis"

HEADING_LABELS = {"title", "section_header"}
DECORATION_LABELS = {"page_header", "page_footer"}


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    with path.open("r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")


def normalized_header_cell(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    return re.sub(r"\s+", " ", text).strip().lower()


def normalized_header(row: dict[str, Any]) -> tuple[str, ...]:
    return tuple(normalized_header_cell(value) for value in row["table"]["header"])


def header_similarity(left: tuple[str, ...], right: tuple[str, ...]) -> float:
    if len(left) != len(right):
        return 0.0
    if not left:
        return 1.0
    return sum(
        SequenceMatcher(None, a, b).ratio() for a, b in zip(left, right)
    ) / len(left)


def first_prov(item: dict[str, Any]) -> dict[str, Any]:
    prov = item.get("prov") or []
    return prov[0] if prov else {}


def page_no(item: dict[str, Any]) -> int | None:
    value = first_prov(item).get("page_no")
    return int(value) if value is not None else None


def bbox(item: dict[str, Any]) -> dict[str, float]:
    return first_prov(item).get("bbox") or {}


def is_above(text_item: dict[str, Any], table_item: dict[str, Any]) -> bool:
    text_box = bbox(text_item)
    table_box = bbox(table_item)
    if not text_box or not table_box:
        return False
    return float(text_box.get("b", 0.0)) >= float(table_box.get("t", 0.0))


def is_below(text_item: dict[str, Any], table_item: dict[str, Any]) -> bool:
    text_box = bbox(text_item)
    table_box = bbox(table_item)
    if not text_box or not table_box:
        return False
    return float(text_box.get("t", 0.0)) <= float(table_box.get("b", 0.0))


def is_running_top_header(text_item: dict[str, Any], page_height: float) -> bool:
    text_box = bbox(text_item)
    if not text_box or page_height <= 0:
        return False
    return float(text_box.get("b", 0.0)) >= page_height * 0.90


def load_section_map(struct_dir: Path) -> dict[tuple[str, int], str]:
    section_map: dict[tuple[str, int], str] = {}
    for path in sorted(struct_dir.glob("*.jsonl")):
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                row = json.loads(line)
                metadata = row.get("metadata") or {}
                container = metadata.get("container") or {}
                if container.get("type") != "tables":
                    continue
                asset_path = str(container.get("asset_path") or "")
                match = re.search(r"/tables/(\d+)\.md$", asset_path)
                if not match:
                    continue
                doc_name = str((metadata.get("source") or {}).get("doc_name") or "")
                section = str((metadata.get("section") or {}).get("title") or "")
                section_map[(doc_name, int(match.group(1)))] = section
    return section_map


def candidate_record(
    left: dict[str, Any],
    right: dict[str, Any],
    document: dict[str, Any],
    page_to_table_indices: dict[int, list[int]],
    texts_by_page: dict[int, list[dict[str, Any]]],
    page_heights: dict[int, float],
    section_map: dict[tuple[str, int], str],
) -> dict[str, Any]:
    left_meta = left["metadata"]
    right_meta = right["metadata"]
    left_index = int(left_meta["docling_table_index"])
    right_index = int(right_meta["docling_table_index"])
    source_tables = document.get("tables") or []
    left_source = source_tables[left_index]
    right_source = source_tables[right_index]
    left_page = page_no(left_source)
    right_page = page_no(right_source)

    left_header = normalized_header(left)
    right_header = normalized_header(right)
    similarity = header_similarity(left_header, right_header)

    boundary_pair = bool(
        left_page is not None
        and right_page is not None
        and page_to_table_indices[left_page]
        and page_to_table_indices[right_page]
        and left_index == page_to_table_indices[left_page][-1]
        and right_index == page_to_table_indices[right_page][0]
    )

    before_right = [
        text
        for text in texts_by_page.get(right_page, [])
        if text.get("label") not in DECORATION_LABELS
        and not is_running_top_header(text, page_heights.get(right_page, 0.0))
        and is_above(text, right_source)
    ]
    after_left = [
        text
        for text in texts_by_page.get(left_page, [])
        if text.get("label") not in DECORATION_LABELS
        and not is_running_top_header(text, page_heights.get(left_page, 0.0))
        and is_below(text, left_source)
    ]
    headings_before_right = [
        str(text.get("text") or "").strip()
        for text in before_right
        if text.get("label") in HEADING_LABELS
    ]
    intervening_texts = [
        str(text.get("text") or "").strip()
        for text in after_left + before_right
        if str(text.get("text") or "").strip()
    ]

    doc_name = str(right_meta.get("document") or "")
    struct_doc_name = doc_name.replace(" ", "_")
    left_section = section_map.get((struct_doc_name, left_index), "")
    right_section = section_map.get((struct_doc_name, right_index), "")
    if not left_section and not right_section:
        matching = [
            value
            for (name, index), value in section_map.items()
            if index in {left_index, right_index}
            and re.sub(r"[^a-z0-9]", "", name.lower())
            == re.sub(r"[^a-z0-9]", "", doc_name.lower())
        ]
        if matching:
            left_section = next(
                (
                    value
                    for (name, index), value in section_map.items()
                    if index == left_index
                    and re.sub(r"[^a-z0-9]", "", name.lower())
                    == re.sub(r"[^a-z0-9]", "", doc_name.lower())
                ),
                "",
            )
            right_section = next(
                (
                    value
                    for (name, index), value in section_map.items()
                    if index == right_index
                    and re.sub(r"[^a-z0-9]", "", name.lower())
                    == re.sub(r"[^a-z0-9]", "", doc_name.lower())
                ),
                "",
            )

    return {
        "document": doc_name,
        "left_table_idx": int(left["table_idx"]),
        "right_table_idx": int(right["table_idx"]),
        "left_docling_table_index": left_index,
        "right_docling_table_index": right_index,
        "left_page": left_page,
        "right_page": right_page,
        "consecutive_table_index": right_index == left_index + 1,
        "consecutive_page": right_page == left_page + 1 if left_page is not None else False,
        "page_boundary_pair": boundary_pair,
        "same_column_count": len(left_header) == len(right_header),
        "exact_normalized_header": left_header == right_header,
        "header_similarity": round(similarity, 6),
        "right_has_meaningful_original_caption": (
            right_meta.get("original_caption_status") == "existing_caption"
        ),
        "heading_before_right_table": bool(headings_before_right),
        "headings_before_right_table": headings_before_right,
        "intervening_body_text": bool(intervening_texts),
        "intervening_texts": intervening_texts,
        "left_section": left_section,
        "right_section": right_section,
        "same_struct_section": bool(left_section and left_section == right_section),
        "left_header": list(left_header),
        "right_header": list(right_header),
        "left_caption": left.get("caption", ""),
        "right_caption": right.get("caption", ""),
    }


def eligible(record: dict[str, Any], minimum_header_similarity: float) -> bool:
    return bool(
        record["consecutive_table_index"]
        and record["consecutive_page"]
        and record["page_boundary_pair"]
        and record["same_column_count"]
        and record["header_similarity"] >= minimum_header_similarity
        and not record["right_has_meaningful_original_caption"]
        and not record["heading_before_right_table"]
        and not record["intervening_body_text"]
    )


def groups_from_pairs(records: list[dict[str, Any]]) -> list[list[int]]:
    next_node = {row["left_table_idx"]: row["right_table_idx"] for row in records}
    previous = {value: key for key, value in next_node.items()}
    starts = sorted(set(next_node) - set(previous))
    groups: list[list[int]] = []
    for start in starts:
        group = [start]
        while group[-1] in next_node:
            group.append(next_node[group[-1]])
        groups.append(group)
    return groups


def summarize_level(records: list[dict[str, Any]], threshold: float) -> dict[str, Any]:
    selected = [row for row in records if eligible(row, threshold)]
    groups = groups_from_pairs(selected)
    return {
        "minimum_header_similarity": threshold,
        "candidate_pairs": len(selected),
        "merge_groups": len(groups),
        "tables_in_groups": sum(len(group) for group in groups),
        "table_count_reduction": sum(len(group) - 1 for group in groups),
        "largest_group_size": max((len(group) for group in groups), default=0),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tables-jsonl", type=Path, default=DEFAULT_TABLES_JSONL)
    parser.add_argument("--docling-dir", type=Path, default=DEFAULT_DOCLING_DIR)
    parser.add_argument("--struct-dir", type=Path, default=DEFAULT_STRUCT_DIR)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    args = parser.parse_args()

    tables = load_jsonl(args.tables_jsonl)
    tables_by_document: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in tables:
        tables_by_document[str(row["metadata"]["document_file"])].append(row)
    for rows in tables_by_document.values():
        rows.sort(key=lambda row: int(row["metadata"]["docling_table_index"]))

    section_map = load_section_map(args.struct_dir)
    records: list[dict[str, Any]] = []
    for document_file, rows in sorted(tables_by_document.items()):
        with (args.docling_dir / document_file).open("r", encoding="utf-8") as f:
            document = json.load(f)
        page_to_table_indices: dict[int, list[int]] = defaultdict(list)
        for index, table in enumerate(document.get("tables") or []):
            source_page = page_no(table)
            if source_page is not None:
                page_to_table_indices[source_page].append(index)
        texts_by_page: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for text in document.get("texts") or []:
            text_page = page_no(text)
            if text_page is not None:
                texts_by_page[text_page].append(text)
        page_heights = {
            int(page["page_no"]): float((page.get("size") or {}).get("height") or 0.0)
            for page in (document.get("pages") or {}).values()
            if page.get("page_no") is not None
        }
        for left, right in zip(rows, rows[1:]):
            records.append(
                candidate_record(
                    left,
                    right,
                    document,
                    page_to_table_indices,
                    texts_by_page,
                    page_heights,
                    section_map,
                )
            )

    cross_page = [row for row in records if row["consecutive_page"]]
    structural = [
        row
        for row in cross_page
        if row["consecutive_table_index"] and row["page_boundary_pair"]
    ]
    exact_header = [row for row in structural if row["exact_normalized_header"]]

    funnel = {
        "input_tables": len(tables),
        "adjacent_retained_table_pairs": len(records),
        "pairs_on_consecutive_pages": len(cross_page),
        "plus_consecutive_source_index_and_page_boundary": len(structural),
        "plus_exact_normalized_header": len(exact_header),
        "blocked_by_meaningful_original_caption": sum(
            row["right_has_meaningful_original_caption"] for row in exact_header
        ),
        "blocked_by_heading_before_next_table": sum(
            row["heading_before_right_table"] for row in exact_header
        ),
        "blocked_by_intervening_body_text": sum(
            row["intervening_body_text"] for row in exact_header
        ),
        "same_struct_section": sum(row["same_struct_section"] for row in exact_header),
        "different_or_unknown_struct_section": sum(
            not row["same_struct_section"] for row in exact_header
        ),
    }
    levels = {
        "exact": summarize_level(records, 1.0),
        "similarity_0.9": summarize_level(records, 0.9),
        "similarity_0.8": summarize_level(records, 0.8),
    }

    strict_records = [row for row in records if eligible(row, 1.0)]
    strict_groups = groups_from_pairs(strict_records)
    table_map = {int(row["table_idx"]): row for row in tables}
    group_rows = []
    for group_id, group in enumerate(
        sorted(strict_groups, key=lambda value: (-len(value), value[0])), start=1
    ):
        members = [table_map[index] for index in group]
        group_rows.append(
            {
                "group_id": group_id,
                "size": len(group),
                "table_indices": group,
                "document": members[0]["metadata"]["document"],
                "docling_table_indices": [
                    member["metadata"]["docling_table_index"] for member in members
                ],
                "pages": [member["metadata"]["page_no"] for member in members],
                "header": members[0]["table"]["header"],
                "captions": [member.get("caption", "") for member in members],
                "row_counts": [member["metadata"]["num_rows"] for member in members],
            }
        )

    args.output_dir.mkdir(parents=True, exist_ok=True)
    write_json(
        args.output_dir / "summary.json",
        {"funnel": funnel, "merge_levels": levels, "strict_groups": group_rows},
    )
    with (args.output_dir / "candidate_pairs.csv").open(
        "w", encoding="utf-8", newline=""
    ) as f:
        fields = [
            "document",
            "left_table_idx",
            "right_table_idx",
            "left_docling_table_index",
            "right_docling_table_index",
            "left_page",
            "right_page",
            "exact_normalized_header",
            "header_similarity",
            "right_has_meaningful_original_caption",
            "heading_before_right_table",
            "intervening_body_text",
            "same_struct_section",
            "left_section",
            "right_section",
            "left_caption",
            "right_caption",
        ]
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(structural)

    print(json.dumps({"funnel": funnel, "merge_levels": levels}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
