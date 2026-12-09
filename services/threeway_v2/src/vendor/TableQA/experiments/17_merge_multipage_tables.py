#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


MAIN_DIR = Path(__file__).resolve().parents[1]
DEFAULT_TABLES_JSONL = (
    MAIN_DIR / "outputs/caption_context_experiments/C5/final_tables.jsonl"
)
DEFAULT_ANALYSIS_JSON = (
    MAIN_DIR / "outputs/multipage_table_merge_analysis/summary.json"
)
DEFAULT_OUTPUT_DIR = MAIN_DIR / "outputs/multipage_table_merge_C5_exact"


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    with path.open("r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def merge_group(
    group_id: int,
    members: list[dict[str, Any]],
    output_table_idx: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    documents = {row["metadata"]["document_file"] for row in members}
    headers = {tuple(row["table"]["header"]) for row in members}
    if len(documents) != 1:
        raise ValueError(f"Merge group {group_id} spans documents: {sorted(documents)}")
    if len(headers) != 1:
        raise ValueError(f"Merge group {group_id} has non-identical headers")

    existing_caption_members = [
        row
        for row in members
        if row["metadata"].get("original_caption_status") == "existing_caption"
    ]
    if len(existing_caption_members) > 1:
        raise ValueError(f"Merge group {group_id} has multiple original captions")

    if existing_caption_members:
        caption = str(existing_caption_members[0].get("caption") or "").strip()
        caption_source = "preserved_original"
        original_caption_status = "existing_caption"
    else:
        caption = ""
        caption_source = "pending_regeneration_after_merge"
        original_caption_status = "missing_caption"

    rows: list[list[str]] = []
    row_provenance: list[dict[str, Any]] = []
    for member in members:
        metadata = member["metadata"]
        for source_row_index, row in enumerate(member["table"]["rows"]):
            row_provenance.append(
                {
                    "row_index": len(rows),
                    "source_table_idx": int(member["table_idx"]),
                    "source_docling_table_index": int(metadata["docling_table_index"]),
                    "source_page": int(metadata["page_no"]),
                    "source_row_index": source_row_index,
                }
            )
            rows.append(row)

    first = members[0]
    first_metadata = first["metadata"]
    source_pages = [int(row["metadata"]["page_no"]) for row in members]
    source_table_indices = [int(row["table_idx"]) for row in members]
    source_docling_indices = [
        int(row["metadata"]["docling_table_index"]) for row in members
    ]
    fragment_captions = [
        {
            "source_table_idx": int(row["table_idx"]),
            "source_docling_table_index": int(row["metadata"]["docling_table_index"]),
            "source_page": int(row["metadata"]["page_no"]),
            "caption": str(row.get("caption") or ""),
            "caption_source": row["metadata"].get("caption_source", ""),
            "original_caption_status": row["metadata"].get(
                "original_caption_status", ""
            ),
        }
        for row in members
    ]

    merged = {
        "table_idx": output_table_idx,
        "source_table_idx": first.get("source_table_idx"),
        "caption": caption,
        "table": {
            "header": list(first["table"]["header"]),
            "rows": rows,
        },
        "metadata": {
            "document": first_metadata["document"],
            "document_file": first_metadata["document_file"],
            "page_no": min(source_pages),
            "page_range": f"{min(source_pages)}-{max(source_pages)}",
            "docling_table_index": min(source_docling_indices),
            "docling_table_index_range": (
                f"{min(source_docling_indices)}-{max(source_docling_indices)}"
            ),
            "docling_label": "merged_table",
            "caption_source": caption_source,
            "original_caption_status": original_caption_status,
            "header_source": first_metadata.get("header_source", ""),
            "transposed": bool(first_metadata.get("transposed", False)),
            "removed_row_section_rows": sum(
                int(row["metadata"].get("removed_row_section_rows", 0))
                for row in members
            ),
            "num_rows": len(rows),
            "num_cols": len(first["table"]["header"]),
            "merge": {
                "is_merged": True,
                "method": "exact_header_consecutive_page_v1",
                "group_id": group_id,
                "source_table_indices": source_table_indices,
                "source_docling_table_indices": source_docling_indices,
                "source_pages": source_pages,
                "fragment_captions": fragment_captions,
                "row_provenance": row_provenance,
            },
        },
        "example_query": [],
    }
    manifest = {
        "group_id": group_id,
        "output_table_idx": output_table_idx,
        "document": first_metadata["document"],
        "document_file": first_metadata["document_file"],
        "source_table_indices": source_table_indices,
        "source_docling_table_indices": source_docling_indices,
        "source_pages": source_pages,
        "source_table_count": len(members),
        "merged_row_count": len(rows),
        "header": first["table"]["header"],
        "caption": caption,
        "caption_source": caption_source,
    }
    return merged, manifest


def copy_unmerged(row: dict[str, Any], output_table_idx: int) -> dict[str, Any]:
    copied = json.loads(json.dumps(row, ensure_ascii=False))
    source_table_idx = int(copied["table_idx"])
    copied["table_idx"] = output_table_idx
    copied["metadata"]["merge"] = {
        "is_merged": False,
        "source_table_indices": [source_table_idx],
    }
    return copied


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tables-jsonl", type=Path, default=DEFAULT_TABLES_JSONL)
    parser.add_argument("--analysis-json", type=Path, default=DEFAULT_ANALYSIS_JSON)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    args = parser.parse_args()

    source_tables = load_jsonl(args.tables_jsonl)
    source_by_id = {int(row["table_idx"]): row for row in source_tables}
    if len(source_by_id) != len(source_tables):
        raise ValueError("Input contains duplicate table_idx values")

    with args.analysis_json.open("r", encoding="utf-8") as f:
        analysis = json.load(f)
    groups = analysis.get("strict_groups") or []

    group_by_first: dict[int, dict[str, Any]] = {}
    member_to_group: dict[int, int] = {}
    for group in groups:
        group_id = int(group["group_id"])
        member_ids = [int(value) for value in group["table_indices"]]
        if len(member_ids) < 2:
            raise ValueError(f"Merge group {group_id} has fewer than two members")
        if member_ids != list(range(member_ids[0], member_ids[-1] + 1)):
            raise ValueError(f"Merge group {group_id} is not contiguous: {member_ids}")
        for member_id in member_ids:
            if member_id in member_to_group:
                raise ValueError(f"Source table {member_id} belongs to multiple groups")
            if member_id not in source_by_id:
                raise ValueError(f"Source table {member_id} does not exist")
            member_to_group[member_id] = group_id
        group_by_first[member_ids[0]] = group

    output_rows: list[dict[str, Any]] = []
    manifest_rows: list[dict[str, Any]] = []
    consumed: set[int] = set()
    for source_id in sorted(source_by_id):
        if source_id in consumed:
            continue
        output_id = len(output_rows)
        group = group_by_first.get(source_id)
        if group is None:
            output_rows.append(copy_unmerged(source_by_id[source_id], output_id))
            consumed.add(source_id)
            continue

        member_ids = [int(value) for value in group["table_indices"]]
        members = [source_by_id[value] for value in member_ids]
        merged, manifest = merge_group(int(group["group_id"]), members, output_id)
        output_rows.append(merged)
        manifest_rows.append(manifest)
        consumed.update(member_ids)

    if consumed != set(source_by_id):
        missing = sorted(set(source_by_id) - consumed)
        raise ValueError(f"Unconsumed source tables: {missing[:20]}")

    input_row_count = sum(len(row["table"]["rows"]) for row in source_tables)
    output_row_count = sum(len(row["table"]["rows"]) for row in output_rows)
    if input_row_count != output_row_count:
        raise ValueError(
            f"Row count changed during merge: input={input_row_count} output={output_row_count}"
        )

    merged_rows = [row for row in output_rows if row["metadata"]["merge"]["is_merged"]]
    pending_caption_rows = [
        row
        for row in merged_rows
        if row["metadata"]["caption_source"] == "pending_regeneration_after_merge"
    ]
    preserved_caption_rows = [
        row
        for row in merged_rows
        if row["metadata"]["caption_source"] == "preserved_original"
    ]
    summary = {
        "input_tables": len(source_tables),
        "input_rows": input_row_count,
        "merge_groups": len(groups),
        "source_tables_in_merge_groups": len(member_to_group),
        "output_tables": len(output_rows),
        "output_rows": output_row_count,
        "table_count_reduction": len(source_tables) - len(output_rows),
        "merged_tables_with_preserved_original_caption": len(preserved_caption_rows),
        "merged_tables_pending_caption_regeneration": len(pending_caption_rows),
        "unmerged_tables": len(output_rows) - len(merged_rows),
        "tables_jsonl": str(args.output_dir / "merged_tables.jsonl"),
        "merge_manifest_jsonl": str(args.output_dir / "merge_manifest.jsonl"),
    }

    write_jsonl(args.output_dir / "merged_tables.jsonl", output_rows)
    write_jsonl(args.output_dir / "merge_manifest.jsonl", manifest_rows)
    write_json(args.output_dir / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
