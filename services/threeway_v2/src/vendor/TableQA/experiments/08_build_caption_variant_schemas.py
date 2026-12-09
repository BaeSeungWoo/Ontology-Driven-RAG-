#!/usr/bin/env python3

from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any


MAIN_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = MAIN_DIR.parent
TABLE2GRAPH_SRC = MAIN_DIR / "src"
if str(TABLE2GRAPH_SRC) not in sys.path:
    sys.path.insert(0, str(TABLE2GRAPH_SRC))

from table2graph.scripts.prepare_fanuc_tables import (  # noqa: E402
    build_ref_text_map,
    convert_docling_table,
)


DEFAULT_DOCLING_DIR = REPO_DIR / "downloads/multidoc/docling_original"
DEFAULT_IMAGE_TABLE_DIR = REPO_DIR / "downloads/multidoc/image_table"
DEFAULT_EXPERIMENT_DIR = MAIN_DIR / "outputs/caption_context_experiments"
DEFAULT_C0_TABLES = REPO_DIR / "results/table_caption_generation/fanuc_table_with_generated_captions.jsonl"
VARIANTS = ("C0", "C1", "C2", "C3", "C4", "C5", "C6")

TRIVIAL_CAPTION_RE = re.compile(
    r"""
    ^\s*
    (?:(?:table|tab\.?|표)\s*)?
    (?:[ivxlcdm]+|\d+)
    (?:[.\-_]\d+)*
    (?:\s*\([a-z0-9]+\)|\s*[a-z])?
    \s*[:.)\]\-–—]*\s*$
    """,
    re.IGNORECASE | re.VERBOSE,
)


def normalized_key(value: str) -> str:
    value = re.sub(r"^output_result_", "", str(value))
    value = re.sub(r"\.jsonl?$", "", value)
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def caption_status(caption: str) -> str:
    text = str(caption or "").strip()
    if not text:
        return "missing_caption"
    if TRIVIAL_CAPTION_RE.fullmatch(text):
        return "trivial_caption"
    return "existing_caption"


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


def image_table_directories(image_table_dir: Path) -> dict[str, Path]:
    directories: dict[str, Path] = {}
    for path in image_table_dir.iterdir():
        if not path.is_dir():
            continue
        key = normalized_key(path.name)
        if key in directories:
            raise ValueError(f"Duplicate normalized image-table directory key: {key}")
        directories[key] = path
    return directories


def build_base_tables(
    docling_dir: Path,
    image_table_dir: Path,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    image_directories = image_table_directories(image_table_dir)
    tables: list[dict[str, Any]] = []
    stats = Counter()

    for source_table_idx, docling_path in enumerate(sorted(docling_dir.glob("*.json"))):
        image_directory = image_directories.get(normalized_key(docling_path.stem))
        if image_directory is None:
            raise ValueError(f"No matching image-table directory for {docling_path}")
        paired_indices = {
            int(path.stem)
            for path in (image_directory / "tables").glob("*.md")
            if path.stem.isdigit()
        }

        with docling_path.open("r", encoding="utf-8") as f:
            document = json.load(f)
        ref_texts = build_ref_text_map(document)

        for docling_table_index, table in enumerate(document.get("tables") or []):
            if docling_table_index not in paired_indices:
                continue
            stats["paired_tables"] += 1
            item, reason = convert_docling_table(
                path=docling_path,
                doc_id=source_table_idx,
                table_idx_in_doc=docling_table_index,
                table=table,
                global_table_idx=len(tables),
                ref_texts=ref_texts,
            )
            if item is None:
                stats[f"skipped_{reason}"] += 1
                continue
            if item["metadata"]["header_source"] == "empty":
                stats["skipped_no_header"] += 1
                continue

            status = caption_status(item["caption"])
            item["metadata"]["original_caption_status"] = status
            tables.append(item)
            stats["final_tables"] += 1
            stats[status] += 1

    return tables, dict(stats)


def load_variant_results(
    path: Path,
    variant: str,
) -> dict[int, dict[str, Any]]:
    results: dict[int, dict[str, Any]] = {}
    for row in load_jsonl(path):
        if row.get("variant") != variant:
            raise ValueError(
                f"Unexpected variant in {path}: expected={variant} actual={row.get('variant')}"
            )
        if row.get("status") != "ok" or not row.get("diagnostics", {}).get("valid", False):
            raise ValueError(
                f"Invalid caption result: variant={variant} table_idx={row.get('table_idx')}"
            )
        table_idx = int(row["table_idx"])
        if table_idx in results:
            raise ValueError(f"Duplicate caption result: variant={variant} table_idx={table_idx}")
        if not str(row.get("generated_caption", "")).strip():
            raise ValueError(f"Empty generated caption: variant={variant} table_idx={table_idx}")
        results[table_idx] = row
    return results


def merge_variant(
    base_tables: list[dict[str, Any]],
    results: dict[int, dict[str, Any]],
    variant: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, int]]:
    target_ids = {
        int(item["table_idx"])
        for item in base_tables
        if item["metadata"]["original_caption_status"]
        in {"missing_caption", "trivial_caption"}
    }
    result_ids = set(results)
    if result_ids != target_ids:
        missing = sorted(target_ids - result_ids)
        unexpected = sorted(result_ids - target_ids)
        raise ValueError(
            f"Caption result IDs do not match targets for {variant}: "
            f"missing={missing[:10]} unexpected={unexpected[:10]}"
        )

    final_tables: list[dict[str, Any]] = []
    schemas: list[dict[str, Any]] = []
    stats = Counter()
    for base_item in base_tables:
        item = copy.deepcopy(base_item)
        table_idx = int(item["table_idx"])
        status = item["metadata"]["original_caption_status"]
        if table_idx in results:
            result = results[table_idx]
            if result.get("caption_status") != status:
                raise ValueError(
                    f"Caption status mismatch: variant={variant} table_idx={table_idx} "
                    f"base={status} result={result.get('caption_status')}"
                )
            if int(result["docling_table_index"]) != int(
                item["metadata"]["docling_table_index"]
            ):
                raise ValueError(
                    f"Docling index mismatch: variant={variant} table_idx={table_idx}"
                )
            if result["document_file"] != item["metadata"]["document_file"]:
                raise ValueError(
                    f"Document mismatch: variant={variant} table_idx={table_idx}"
                )
            item["caption"] = str(result["generated_caption"]).strip()
            item["metadata"]["caption_source"] = "generated"
            item["metadata"]["caption_variant"] = variant
            stats["generated_captions"] += 1
            stats[f"generated_from_{status}"] += 1
        else:
            item["metadata"]["caption_source"] = "docling"
            item["metadata"]["caption_variant"] = "existing"
            stats["preserved_existing_captions"] += 1

        final_tables.append(item)
        schemas.append(
            {
                "table_schema": (
                    f"Caption: {item['caption']}; "
                    f"Headers: {item['table']['header']};"
                ),
                "source_table_idx": item["source_table_idx"],
                "table_idx": table_idx,
            }
        )

    stats["final_tables"] = len(final_tables)
    stats["schemas"] = len(schemas)
    return final_tables, schemas, dict(stats)


def merge_c0(
    base_tables: list[dict[str, Any]],
    c0_path: Path,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, int]]:
    c0_rows = load_jsonl(c0_path)
    lookup = {
        (
            row["metadata"]["document_file"],
            int(row["metadata"]["docling_table_index"]),
        ): row
        for row in c0_rows
    }
    if len(lookup) != len(c0_rows):
        raise ValueError(f"Duplicate C0 source IDs in {c0_path}")

    final_tables: list[dict[str, Any]] = []
    schemas: list[dict[str, Any]] = []
    stats = Counter()
    for base_item in base_tables:
        item = copy.deepcopy(base_item)
        key = (
            item["metadata"]["document_file"],
            int(item["metadata"]["docling_table_index"]),
        )
        c0_item = lookup.get(key)
        if c0_item is None:
            raise ValueError(f"C0 table not found for source ID {key}")
        if c0_item["table"] != item["table"]:
            raise ValueError(f"C0 table content mismatch for source ID {key}")

        item["caption"] = str(c0_item["caption"]).strip()
        item["metadata"]["caption_source"] = (
            "generated" if c0_item.get("caption_is_generated") else "docling"
        )
        item["metadata"]["caption_variant"] = "C0"
        if c0_item.get("caption_is_generated"):
            stats["generated_captions"] += 1
        else:
            stats["preserved_existing_captions"] += 1

        table_idx = int(item["table_idx"])
        final_tables.append(item)
        schemas.append(
            {
                "table_schema": (
                    f"Caption: {item['caption']}; "
                    f"Headers: {item['table']['header']};"
                ),
                "source_table_idx": item["source_table_idx"],
                "table_idx": table_idx,
            }
        )

    stats["source_c0_tables"] = len(c0_rows)
    stats["excluded_c0_tables"] = len(c0_rows) - len(final_tables)
    stats["final_tables"] = len(final_tables)
    stats["schemas"] = len(schemas)
    return final_tables, schemas, dict(stats)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Merge C0-C6 captions into final table and schema files."
    )
    parser.add_argument("--docling-dir", type=Path, default=DEFAULT_DOCLING_DIR)
    parser.add_argument("--image-table-dir", type=Path, default=DEFAULT_IMAGE_TABLE_DIR)
    parser.add_argument("--experiment-dir", type=Path, default=DEFAULT_EXPERIMENT_DIR)
    parser.add_argument("--c0-tables", type=Path, default=DEFAULT_C0_TABLES)
    parser.add_argument("--variants", nargs="+", choices=VARIANTS, default=list(VARIANTS))
    parser.add_argument("--expected-tables", type=int, default=6747)
    parser.add_argument("--expected-targets", type=int, default=6182)
    return parser


def main() -> int:
    args = build_arg_parser().parse_args()
    base_tables, filter_stats = build_base_tables(
        docling_dir=args.docling_dir,
        image_table_dir=args.image_table_dir,
    )
    if len(base_tables) != args.expected_tables:
        raise ValueError(
            f"Expected {args.expected_tables} final tables, found {len(base_tables)}. "
            f"Filter stats: {filter_stats}"
        )

    expected_ids = list(range(len(base_tables)))
    actual_ids = [int(item["table_idx"]) for item in base_tables]
    if actual_ids != expected_ids:
        raise ValueError("Base table_idx values are not contiguous and ordered.")

    summaries = {}
    for variant in args.variants:
        variant_dir = args.experiment_dir / variant
        if variant == "C0":
            final_tables, schemas, merge_stats = merge_c0(
                base_tables=base_tables,
                c0_path=args.c0_tables,
            )
            result_path = args.c0_tables
        else:
            result_path = variant_dir / "caption_results.jsonl"
            results = load_variant_results(result_path, variant)
            if len(results) != args.expected_targets:
                raise ValueError(
                    f"Expected {args.expected_targets} caption results for {variant}, "
                    f"found {len(results)}."
                )
            final_tables, schemas, merge_stats = merge_variant(
                base_tables=base_tables,
                results=results,
                variant=variant,
            )
        table_path = variant_dir / "final_tables.jsonl"
        schema_path = variant_dir / "final_schema.jsonl"
        summary_path = variant_dir / "schema_summary.json"
        summary = {
            "variant": variant,
            "filter_stats": filter_stats,
            "merge_stats": merge_stats,
            "caption_results": str(result_path),
            "final_tables": str(table_path),
            "final_schema": str(schema_path),
        }
        write_jsonl(table_path, final_tables)
        write_jsonl(schema_path, schemas)
        write_json(summary_path, summary)
        summaries[variant] = summary

    print(json.dumps(summaries, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
