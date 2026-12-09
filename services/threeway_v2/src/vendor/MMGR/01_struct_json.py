#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


MAIN_DIR = Path(__file__).resolve().parent
DEFAULT_INPUT_DIR = MAIN_DIR / "input/struct"
DEFAULT_OUTPUT_DIR = MAIN_DIR / "outputs/struct_json"


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for line_no, line in enumerate(f, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{line_no}: invalid JSONL record: {exc}") from exc
            if not isinstance(record, dict):
                raise ValueError(f"{path}:{line_no}: expected object, got {type(record).__name__}")
            records.append(record)
    return records


def write_json_array(records: list[dict[str, Any]], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=2)
        f.write("\n")


def convert_file(input_path: Path, output_dir: Path) -> tuple[Path, int]:
    records = load_jsonl(input_path)
    output_path = output_dir / f"{input_path.stem}.json"
    write_json_array(records, output_path)
    return output_path, len(records)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Convert struct JSONL files to JSON array files."
    )
    parser.add_argument(
        "--input-dir",
        type=Path,
        default=DEFAULT_INPUT_DIR,
        help=f"Input directory containing *.jsonl files. Default: {DEFAULT_INPUT_DIR}",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help=f"Output directory for *.json files. Default: {DEFAULT_OUTPUT_DIR}",
    )
    return parser


def main() -> int:
    args = build_arg_parser().parse_args()

    input_paths = sorted(args.input_dir.glob("*.jsonl"))
    if not input_paths:
        print(f"No JSONL files found in {args.input_dir}", file=sys.stderr)
        return 1

    for input_path in input_paths:
        output_path, record_count = convert_file(input_path, args.output_dir)
        print(f"[ok] {input_path} -> {output_path} ({record_count} records)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
