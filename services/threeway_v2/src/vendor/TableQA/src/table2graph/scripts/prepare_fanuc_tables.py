import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path


def clean_text(value):
    if value is None:
        return ""
    text = str(value).replace("\u00a0", " ")
    return re.sub(r"\s+", " ", text).strip()


def doc_name_from_path(path):
    name = re.sub(r"^output_result_", "", path.stem)
    return name.replace("_", " ")


def build_ref_text_map(doc):
    refs = {}
    for item in doc.get("texts") or []:
        ref = item.get("self_ref")
        text = clean_text(item.get("text") or item.get("orig") or "")
        if ref and text:
            refs[ref] = text
    return refs


def table_page_no(table):
    prov = table.get("prov") or []
    if prov and isinstance(prov[0], dict):
        return prov[0].get("page_no")
    return None


def grid_to_matrix(table):
    data = table.get("data") or {}
    num_rows = int(data.get("num_rows") or 0)
    num_cols = int(data.get("num_cols") or 0)
    cells = data.get("table_cells") or []

    if num_rows and num_cols and cells:
        matrix = [["" for _ in range(num_cols)] for _ in range(num_rows)]
        col_header_flags = [[False for _ in range(num_cols)] for _ in range(num_rows)]
        row_header_flags = [[False for _ in range(num_cols)] for _ in range(num_rows)]
        row_section_flags = [[False for _ in range(num_cols)] for _ in range(num_rows)]

        for cell in cells:
            text = clean_text(cell.get("text", ""))
            r0 = max(int(cell.get("start_row_offset_idx") or 0), 0)
            r1 = int(cell.get("end_row_offset_idx") or (r0 + 1))
            c0 = max(int(cell.get("start_col_offset_idx") or 0), 0)
            c1 = int(cell.get("end_col_offset_idx") or (c0 + 1))
            r1 = min(r1, num_rows)
            c1 = min(c1, num_cols)

            for r in range(r0, r1):
                for c in range(c0, c1):
                    if text:
                        matrix[r][c] = text
                    col_header_flags[r][c] = col_header_flags[r][c] or bool(cell.get("column_header"))
                    row_header_flags[r][c] = row_header_flags[r][c] or bool(cell.get("row_header"))
                    row_section_flags[r][c] = row_section_flags[r][c] or bool(cell.get("row_section"))
        return matrix, col_header_flags, row_header_flags, row_section_flags

    matrix = []
    col_header_flags = []
    row_header_flags = []
    row_section_flags = []
    for row in data.get("grid") or []:
        out_row = []
        out_col_flags = []
        out_row_flags = []
        out_section_flags = []
        for cell in row:
            if isinstance(cell, dict):
                out_row.append(clean_text(cell.get("text", "")))
                out_col_flags.append(bool(cell.get("column_header")))
                out_row_flags.append(bool(cell.get("row_header")))
                out_section_flags.append(bool(cell.get("row_section")))
            else:
                out_row.append(clean_text(cell))
                out_col_flags.append(False)
                out_row_flags.append(False)
                out_section_flags.append(False)
        matrix.append(out_row)
        col_header_flags.append(out_col_flags)
        row_header_flags.append(out_row_flags)
        row_section_flags.append(out_section_flags)

    width = max((len(row) for row in matrix), default=0)
    if width:
        matrix = [row + [""] * (width - len(row)) for row in matrix]
        col_header_flags = [row + [False] * (width - len(row)) for row in col_header_flags]
        row_header_flags = [row + [False] * (width - len(row)) for row in row_header_flags]
        row_section_flags = [row + [False] * (width - len(row)) for row in row_section_flags]
    return matrix, col_header_flags, row_header_flags, row_section_flags


def nonempty_count(matrix):
    return sum(1 for row in matrix for cell in row if cell)


def flag_rows(flags):
    return [idx for idx, row in enumerate(flags) if any(row)]


def flag_cols(flags):
    width = max((len(row) for row in flags), default=0)
    return [col for col in range(width) if any(row[col] for row in flags if col < len(row))]


def unique_texts(values):
    out = []
    for value in values:
        text = clean_text(value)
        if text and text not in out:
            out.append(text)
    return out


def prefix_value(prefix, value):
    prefix = clean_text(prefix)
    value = clean_text(value)
    if not prefix:
        return value
    if not value:
        return prefix
    if value.startswith(prefix + " / ") or value == prefix:
        return value
    return f"{prefix} / {value}"


def merge_row_sections(matrix, row_header_flags, row_section_flags):
    """Attach each row_section label to following row_header rows, then remove section-only rows."""
    if not matrix:
        return matrix, row_header_flags, 0, {}

    row_header_cols = flag_cols(row_header_flags)
    merged_matrix = []
    merged_row_header_flags = []
    old_to_new_row = {}
    active_section = ""
    merged_rows = 0
    removed_section_rows = 0

    for old_row_idx, (row, row_flags, section_flags) in enumerate(
        zip(matrix, row_header_flags, row_section_flags)
    ):
        section_parts = unique_texts(cell for cell, is_section in zip(row, section_flags) if is_section)
        if section_parts:
            active_section = " / ".join(section_parts)
            removed_section_rows += 1
            continue

        new_row = list(row)
        if active_section:
            target_cols = [col for col in row_header_cols if col < len(new_row) and new_row[col]]
            if not target_cols:
                target_cols = [idx for idx, value in enumerate(new_row) if value][:1]
            for col in target_cols:
                new_value = prefix_value(active_section, new_row[col])
                if new_value != new_row[col]:
                    merged_rows += 1
                new_row[col] = new_value

        merged_matrix.append(new_row)
        merged_row_header_flags.append(list(row_flags))
        old_to_new_row[old_row_idx] = len(merged_matrix) - 1

    return merged_matrix, merged_row_header_flags, removed_section_rows, old_to_new_row


def transpose_matrix(matrix):
    if not matrix:
        return []
    width = max(len(row) for row in matrix)
    padded = [row + [""] * (width - len(row)) for row in matrix]
    return [list(row) for row in zip(*padded)]


def merge_header(matrix, header_rows):
    width = max((len(row) for row in matrix), default=0)
    if width == 0:
        return []
    if not header_rows:
        return [""] * width

    headers = []
    for col in range(width):
        parts = []
        for row_idx in header_rows:
            if row_idx < len(matrix):
                value = clean_text(matrix[row_idx][col])
                if value and value not in parts:
                    parts.append(value)
        headers.append(" / ".join(parts).strip())
    return headers


def duplicate_header_ratio(headers):
    nonempty_headers = [header for header in headers if header]
    if not nonempty_headers:
        return 0.0
    counts = Counter(nonempty_headers)
    return counts.most_common(1)[0][1] / len(nonempty_headers)


def average_header_length(headers):
    nonempty_headers = [header for header in headers if header]
    if not nonempty_headers:
        return 0.0
    return sum(len(header) for header in nonempty_headers) / len(nonempty_headers)


def is_suspicious_layout_artifact(caption, headers, rows):
    """Detect Docling table false positives caused by repeated long layout-box labels."""
    return (
        not caption
        and len(rows) <= 2
        and duplicate_header_ratio(headers) >= 0.8
        and average_header_length(headers) > 80
    )


def bit_label(value):
    text = clean_text(value).lower()
    match = re.fullmatch(r"(?:#|bit\s*)([0-7])", text)
    return int(match.group(1)) if match else None


def is_bit_layout_header(headers):
    nonempty_headers = [header for header in headers if clean_text(header)]
    if not nonempty_headers:
        return False

    bit_count = sum(bit_label(header) is not None for header in nonempty_headers)
    return bit_count >= 6 and bit_count / len(nonempty_headers) >= 0.7


def is_bit_layout_artifact(caption, headers, rows, max_rows):
    return not caption and len(rows) <= max_rows and is_bit_layout_header(headers)


def normalize_rows(matrix, first_data_row):
    rows = []
    for row in matrix[first_data_row:]:
        cleaned = [clean_text(cell) for cell in row]
        if any(cleaned):
            rows.append(cleaned)
    return rows


def build_caption(table, ref_texts=None):
    captions = table.get("captions") or []
    ref_texts = ref_texts or {}
    caption_parts = []
    for caption in captions:
        if isinstance(caption, dict) and "$ref" in caption:
            caption_parts.append(ref_texts.get(caption["$ref"], ""))
        else:
            caption_parts.append(str(caption))
    return clean_text(" ".join(part for part in caption_parts if part))


def convert_docling_table(
    path,
    doc_id,
    table_idx_in_doc,
    table,
    global_table_idx,
    ref_texts=None,
    skip_bit_layout=False,
    bit_layout_max_rows=3,
):
    matrix, col_header_flags, row_header_flags, row_section_flags = grid_to_matrix(table)
    if not matrix or nonempty_count(matrix) == 0:
        return None, "empty"
    if table.get("label") == "document_index":
        return None, "document_index"

    caption = build_caption(table, ref_texts)
    col_header_rows = flag_rows(col_header_flags)
    row_header_cols = flag_cols(row_header_flags)

    if not caption and not col_header_rows and not row_header_cols:
        return None, "no_caption_or_header"

    matrix, row_header_flags, removed_section_rows, old_to_new_row = merge_row_sections(
        matrix, row_header_flags, row_section_flags
    )
    if not matrix:
        return None, "no_data_rows"

    transposed = False
    if col_header_rows:
        header_rows = [old_to_new_row[row] for row in col_header_rows if row in old_to_new_row]
        normalized_matrix = matrix
    elif row_header_cols:
        normalized_matrix = transpose_matrix(matrix)
        header_rows = row_header_cols
        transposed = True
    else:
        normalized_matrix = matrix
        header_rows = []

    headers = merge_header(normalized_matrix, header_rows)
    if header_rows:
        rows = normalize_rows(normalized_matrix, max(header_rows) + 1)
        header_source = "row_header_transposed" if transposed else "column_header"
    else:
        rows = normalize_rows(normalized_matrix, 0)
        header_source = "empty"

    if not rows:
        return None, "no_data_rows"
    if not headers:
        headers = [""] * len(rows[0])
    if is_suspicious_layout_artifact(caption, headers, rows):
        return None, "suspicious_layout_artifact"
    if skip_bit_layout and is_bit_layout_artifact(caption, headers, rows, bit_layout_max_rows):
        return None, "bit_layout_artifact"

    doc_name = doc_name_from_path(path)
    item = {
        "table_idx": global_table_idx,
        "source_table_idx": doc_id,
        "caption": caption,
        "table": {
            "header": headers,
            "rows": rows,
        },
        "metadata": {
            "document": doc_name,
            "document_file": path.name,
            "page_no": table_page_no(table),
            "docling_table_index": table_idx_in_doc,
            "docling_label": table.get("label"),
            "caption_source": "docling" if caption else "empty",
            "header_source": header_source,
            "transposed": transposed,
            "removed_row_section_rows": removed_section_rows,
            "num_rows": len(rows),
            "num_cols": len(headers),
        },
        "example_query": [],
    }
    return item, None


def write_schema_file(table_file, schema_file):
    with table_file.open("r", encoding="utf-8") as table_in, schema_file.open("w", encoding="utf-8") as schema_out:
        for line in table_in:
            item = json.loads(line)
            schema = {
                "table_schema": f"Caption: {item['caption']}; Headers: {item['table']['header']};",
                "source_table_idx": item["source_table_idx"],
                "table_idx": item["table_idx"],
            }
            schema_out.write(json.dumps(schema, ensure_ascii=False) + "\n")


def main():
    parser = argparse.ArgumentParser(description="Prepare FANUC Docling tables for T-RAG graph indexing.")
    parser.add_argument(
        "--input-dir",
        type=Path,
        default=Path("/home/minssay/GraphRAG-Benchmark/downloads/multidoc/docling_original"),
    )
    parser.add_argument("--output-dir", type=Path, default=Path("data/fanuc"))
    parser.add_argument("--dataset", type=str, default="fanuc")
    parser.add_argument(
        "--skip-bit-layout",
        action="store_true",
        help="Skip captionless #7..#0/bit 7..bit 0 layout diagrams with few rows.",
    )
    parser.add_argument("--bit-layout-max-rows", type=int, default=3)
    args = parser.parse_args()

    args.output_dir.mkdir(parents=True, exist_ok=True)
    table_file = args.output_dir / f"{args.dataset}_table.jsonl"
    schema_file = args.output_dir / f"{args.dataset}_schema.jsonl"
    stats_file = args.output_dir / f"{args.dataset}_prepare_stats.json"

    doc_paths = sorted(args.input_dir.glob("*.json"))
    stats = Counter()
    per_doc = defaultdict(Counter)
    global_table_idx = 0

    with table_file.open("w", encoding="utf-8") as table_out:
        for doc_id, path in enumerate(doc_paths):
            with path.open("r", encoding="utf-8") as f:
                doc = json.load(f)

            tables = doc.get("tables") or []
            ref_texts = build_ref_text_map(doc)
            stats["raw_tables"] += len(tables)
            per_doc[path.name]["raw_tables"] += len(tables)

            for table_idx_in_doc, table in enumerate(tables):
                item, reason = convert_docling_table(
                    path,
                    doc_id,
                    table_idx_in_doc,
                    table,
                    global_table_idx,
                    ref_texts,
                    skip_bit_layout=args.skip_bit_layout,
                    bit_layout_max_rows=args.bit_layout_max_rows,
                )
                if item is None:
                    stats[f"skipped_{reason}"] += 1
                    per_doc[path.name][f"skipped_{reason}"] += 1
                    continue

                table_out.write(json.dumps(item, ensure_ascii=False) + "\n")
                stats["written_tables"] += 1
                per_doc[path.name]["written_tables"] += 1
                if item["metadata"]["removed_row_section_rows"]:
                    stats["tables_with_row_section_merge"] += 1
                    stats["removed_row_section_rows"] += item["metadata"]["removed_row_section_rows"]
                global_table_idx += 1

    write_schema_file(table_file, schema_file)

    output_stats = {
        "stats": dict(stats),
        "per_doc": {doc: dict(counter) for doc, counter in per_doc.items()},
        "table_file": str(table_file),
        "schema_file": str(schema_file),
    }
    with stats_file.open("w", encoding="utf-8") as f:
        json.dump(output_stats, f, indent=2, ensure_ascii=False)

    print(json.dumps(output_stats["stats"], indent=2, ensure_ascii=False))
    print(f"wrote: {table_file}")
    print(f"wrote: {schema_file}")
    print(f"wrote: {stats_file}")


if __name__ == "__main__":
    main()
