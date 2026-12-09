#!/usr/bin/env python3

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path
from typing import Any


MAIN_DIR = Path(__file__).resolve().parent
DEFAULT_INPUT_DIR = MAIN_DIR / "outputs/struct_json"
DEFAULT_OUTPUT_DIR = MAIN_DIR / "outputs/text_only"


def load_json_array(path: Path) -> list[dict[str, Any]]:
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError(f"{path}: expected JSON array, got {type(data).__name__}")
    for index, record in enumerate(data):
        if not isinstance(record, dict):
            raise ValueError(f"{path}:{index}: expected object, got {type(record).__name__}")
    return data


def parse_page_range(page_range: str) -> tuple[int, int]:
    parts = page_range.split("-", maxsplit=1)
    if len(parts) == 1:
        page = int(parts[0])
        return page, page
    return int(parts[0]), int(parts[1])


def normalize_pages(record: dict[str, Any]) -> None:
    pages = record.setdefault("metadata", {}).setdefault("pages", {})
    page_range = pages.get("range")
    if not isinstance(page_range, str):
        raise ValueError(f"{record.get('chunk_id', '<unknown>')}: missing page range")

    start, end = parse_page_range(page_range)
    pages["range"] = str(start) if start == end else f"{start}-{end}"
    pages["start"] = start
    pages["end"] = end


def extract_text_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    text_records: list[dict[str, Any]] = []
    for record in records:
        container_type = (
            record.get("metadata", {})
            .get("container", {})
            .get("type")
        )
        if container_type != "texts":
            continue

        text_record = copy.deepcopy(record)
        normalize_pages(text_record)
        text_records.append(text_record)
    return text_records


def write_json_array(records: list[dict[str, Any]], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=2)
        f.write("\n")


def convert_file(input_path: Path, output_dir: Path) -> tuple[Path, int]:
    records = load_json_array(input_path)
    text_records = extract_text_records(records)
    output_path = output_dir / input_path.name
    write_json_array(text_records, output_path)
    return output_path, len(text_records)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Extract text-only records from struct JSON files."
    )
    parser.add_argument(
        "--input-dir",
        type=Path,
        default=DEFAULT_INPUT_DIR,
        help=f"Input directory containing struct *.json files. Default: {DEFAULT_INPUT_DIR}",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help=f"Output directory for text-only *.json files. Default: {DEFAULT_OUTPUT_DIR}",
    )
    return parser


def main() -> int:
    args = build_arg_parser().parse_args()

    input_paths = sorted(args.input_dir.glob("*.json"))
    if not input_paths:
        print(f"No JSON files found in {args.input_dir}", file=sys.stderr)
        return 1

    for input_path in input_paths:
        output_path, record_count = convert_file(input_path, args.output_dir)
        print(f"[ok] {input_path} -> {output_path} ({record_count} text records)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
