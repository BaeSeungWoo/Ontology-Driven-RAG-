#!/usr/bin/env python3

from __future__ import annotations

import argparse
import bisect
import concurrent.futures
import hashlib
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


MAIN_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = MAIN_DIR.parent
TABLE2GRAPH_SRC = MAIN_DIR / "src"
if str(TABLE2GRAPH_SRC) not in sys.path:
    sys.path.insert(0, str(TABLE2GRAPH_SRC))

from table2graph.scripts.prepare_fanuc_tables import (  # noqa: E402
    build_caption,
    build_ref_text_map,
    flag_cols,
    flag_rows,
    grid_to_matrix,
    is_suspicious_layout_artifact,
    merge_header,
    merge_row_sections,
    nonempty_count,
    normalize_rows,
    transpose_matrix,
)


DEFAULT_DOCLING_DIR = REPO_DIR / "downloads/multidoc/docling_original"
DEFAULT_IMAGE_TABLE_DIR = REPO_DIR / "downloads/multidoc/image_table"
DEFAULT_STRUCT_DIR = REPO_DIR / "downloads/multidoc/struct"
DEFAULT_OUTPUT_DIR = MAIN_DIR / "outputs/caption_context_experiments"
DEFAULT_MODEL = "gpt-4o-mini"
DEFAULT_BASE_URL = "https://api.openai.com/v1"
RETRYABLE_HTTP_CODES = {408, 409, 429, 500, 502, 503, 504}
VARIANTS = ("C1", "C2", "C3", "C4", "C5", "C6")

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

FEW_SHOT_EXAMPLES = [
    {
        "table_text": "\n".join(
            [
                "R0 | C0: Item | C1: I/O Link | C2: I/O Link i",
                "R1 | C0: Transfer speed | C1: 1 Mbps | C2: 10 Mbps",
                "R2 | C0: Number of occupied groups | C1: 1 group | C2: 1 to 16 groups",
            ]
        ),
        "caption": "Specification comparison of the I/O Link i and I/O Link",
    },
    {
        "table_text": "\n".join(
            [
                "R0 | C0: Channel | C1: I/O Link | C2: I/O Link i",
                "R1 | C0: Channel 1 | C1: Available | C2: Available",
                "R2 | C0: Channel 2 | C1: Not available | C2: Available",
            ]
        ),
        "caption": "Number of channels available for the I/O Link i and I/O Link",
    },
    {
        "table_text": "\n".join(
            [
                "R0 | C0: Address | C1: #7 | C2: #6 | C3: #5",
                "R1 | C0: Channel 1 | C1: Status alarm | C2: Reserved | C3: System relay",
                "R2 | C0: Channel 2 | C1: Status alarm | C2: Reserved | C3: System relay",
            ]
        ),
        "caption": "System relay area related to a status alarm address map",
    },
    {
        "table_text": "\n".join(
            [
                "R0 | C0: Number of points | C1: 16 points (per module)",
                "R1 | C0: Rated load voltage | C1: 24 VDC",
                "R2 | C0: Maximum load current | C1: 0.2 A/point",
            ]
        ),
        "caption": "DO (output signal specifications)",
    },
    {
        "table_text": "\n".join(
            [
                "R0 | C0: Parameter number | C1: Setting of Input by Incremental value | C2: Setting of Input by Total value | C3: Description",
                "R1 | C0: 3620 | C1: 0 | C2: 1 | C3: Compensation value input method",
                "R2 | C0: 3621 | C1: 0 | C2: 1 | C3: Compensation point setting",
            ]
        ),
        "caption": "Parameter setting of bi-directional pitch error compensation",
    },
    {
        "table_text": "\n".join(
            [
                "R0 | C0: Parameter No. | C1: Value | C2: Content",
                "R1 | C0: 1023 | C1: 1 | C2: Axis setting",
                "R2 | C0: 1023 | C1: 2 | C2: Axis setting",
            ]
        ),
        "caption": "Parameter setting example",
    },
]


def clean_text(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value).replace("\u00a0", " ")).strip()


def normalized_key(value: str) -> str:
    value = re.sub(r"^output_result_", "", str(value))
    value = re.sub(r"\.jsonl?$", "", value)
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def caption_status(caption: str) -> str:
    text = clean_text(caption)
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


def page_range(value: Any) -> tuple[int, int] | None:
    match = re.fullmatch(r"\s*(\d+)(?:-(\d+))?\s*", str(value or ""))
    if not match:
        return None
    start = int(match.group(1))
    end = int(match.group(2) or start)
    return min(start, end), max(start, end)


def pages_overlap(left: tuple[int, int] | None, right: tuple[int, int] | None) -> bool:
    if left is None or right is None:
        return False
    return max(left[0], right[0]) <= min(left[1], right[1])


def table_index_from_asset_path(asset_path: Any) -> int | None:
    match = re.search(r"/tables/(\d+)\.md$", str(asset_path or ""))
    return int(match.group(1)) if match else None


def section_hierarchy(doc_name: str, section_title: str) -> str:
    parts = [part.strip() for part in section_title.split(" > ") if part.strip()]
    section_parts = parts[1:] if len(parts) > 1 else []
    return " > ".join([doc_name, *section_parts])


def render_examples() -> str:
    lines = ["Examples of the desired caption style:"]
    for index, example in enumerate(FEW_SHOT_EXAMPLES, start=1):
        lines.extend(
            [
                "",
                f"Example {index} table text:",
                "```text",
                example["table_text"],
                "```",
                f'Example {index} output: {{"caption": "{example["caption"]}"}}',
            ]
        )
    return "\n".join(lines)


def build_context(
    variant: str,
    hierarchy: str,
    same_page_texts: list[str],
    previous_text: str,
    next_text: str,
) -> str:
    parts = [hierarchy]
    if variant == "C2" and same_page_texts:
        parts.extend(["Text from the same page and section:", "\n\n".join(same_page_texts)])
    elif variant == "C3" and previous_text:
        parts.extend(["Text immediately before the table:", previous_text])
    elif variant == "C4" and next_text:
        parts.extend(["Text immediately after the table:", next_text])
    elif variant == "C5":
        if previous_text:
            parts.extend(["Text immediately before the table:", previous_text])
        if next_text:
            parts.extend(["Text immediately after the table:", next_text])
    return "\n\n".join(parts)


def build_messages(table_text: str, headers: list[str], context: str) -> list[dict[str, str]]:
    prompt = "\n".join(
        [
            "You are generating a concise caption for a technical manual table.",
            "",
            "Table notation:",
            "- Each line is one table row.",
            "- R means row index, for example R0 is row 0.",
            "- C means column index, for example C1 is column 1.",
            "- `R2 | C0: Axis control | C1: Max. 32 axes` means row 2 has cells in columns 0 and 1.",
            "- R0 and other early rows often contain headers; later rows usually contain table data.",
            "- The R/C labels are structural coordinates only. Do not mention R0, C0, row index, or column index in the caption.",
            "",
            "Requirements:",
            "- Use only the table and supplied context.",
            "- Describe the table itself. Use the context only to disambiguate its subject and meaning.",
            "- Do not invent parameter numbers, signal names, model names, units, or functions.",
            "- Return only a JSON object with one key: caption.",
            "- The caption value should be a concise caption phrase or short sentence.",
            "- Keep the caption value between 4 and 24 words.",
            "- Match the style of the examples: direct, specific, and caption-like.",
            "- Do not copy table rows, R/C coordinates, separators, or raw cells as the answer.",
            "",
            'Expected output format: {"caption": "one concise table caption"}',
            "",
            render_examples(),
            "",
            "Document and section context:",
            context,
            "",
            f"Detected headers: {headers}",
            "",
            "Table text:",
            "```text",
            table_text,
            "```",
            "",
            'Return only {"caption": "..."} now.',
        ]
    )
    return [
        {
            "role": "system",
            "content": (
                "Generate faithful, concise table captions for technical manuals. "
                "The input table uses R/C coordinates where R means row and C means column. "
                "Never mention row or column coordinate labels in the caption. "
                "Match the provided few-shot caption style. "
                "Return only valid JSON with key caption."
            ),
        },
        {"role": "user", "content": prompt},
    ]


def build_c6_messages(
    table_text: str,
    hierarchy: str,
    additional_context: str,
) -> list[dict[str, str]]:
    prompt = "\n".join(
        [
            "You are generating a concise caption for a technical manual table.",
            "",
            "Table notation:",
            "- Each line is one table row.",
            "- R means row index, for example R0 is row 0.",
            "- C means column index, for example C1 is column 1.",
            "- `R2 | C0: Axis control | C1: Max. 32 axes` means row 2 has cells in columns 0 and 1.",
            "- R0 and other early rows often contain headers; later rows usually contain table data.",
            "- The R/C labels are structural coordinates only. Do not mention R0, C0, row index, or column index in the caption.",
            "",
            "Requirements:",
            "- Use only the table and supplied context.",
            "- Describe the table itself. Use the context only to disambiguate its subject and meaning.",
            "- Do not invent parameter numbers, signal names, model names, units, or functions.",
            "- Return only a JSON object with one key: caption.",
            "- The caption value should be a concise caption phrase or short sentence.",
            "- Keep the caption value between 4 and 24 words.",
            "- Match the style of the examples: direct, specific, and caption-like.",
            "- Do not copy table rows, R/C coordinates, separators, or raw cells as the answer.",
            "",
            'Expected output format: {"caption": "one concise table caption"}',
            "",
            render_examples(),
            "",
            "Document and section context:",
            hierarchy,
            "",
            "Additional context for interpreting the table and generating its caption:",
            "<additional_context>",
            additional_context,
            "</additional_context>",
            "",
            "Table text:",
            "<table>",
            table_text,
            "</table>",
            "",
            "Use the additional context only to interpret the table.",
            "Generate a caption for the table itself, not for the surrounding section.",
            'Return only {"caption": "..."} now.',
        ]
    )
    return [
        {
            "role": "system",
            "content": (
                "Generate faithful, concise table captions for technical manuals. "
                "The input table uses R/C coordinates where R means row and C means column. "
                "Never mention row or column coordinate labels in the caption. "
                "Match the provided few-shot caption style. "
                "Return only valid JSON with key caption."
            ),
        },
        {"role": "user", "content": prompt},
    ]


def get_token_encoding(model_name: str) -> Any:
    try:
        import tiktoken
    except ImportError as exc:
        raise RuntimeError("C6 requires tiktoken to enforce the prompt token limit.") from exc
    try:
        return tiktoken.encoding_for_model(model_name)
    except KeyError:
        return tiktoken.get_encoding("o200k_base")


def message_content_tokens(messages: list[dict[str, str]], encoding: Any) -> int:
    return sum(len(encoding.encode(message["content"])) for message in messages)


def build_c6_messages_with_budget(
    table_text: str,
    hierarchy: str,
    section_rows: list[tuple[int, dict[str, Any]]],
    table_position: int,
    model_name: str,
    max_prompt_tokens: int,
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    encoding = get_token_encoding(model_name)
    chunks = [
        {
            "position": position,
            "chunk_id": row.get("chunk_id"),
            "text": str(row.get("text", "")).strip(),
        }
        for position, row in section_rows
        if str(row.get("text", "")).strip()
    ]
    full_context = "\n\n".join(chunk["text"] for chunk in chunks)
    full_messages = build_c6_messages(table_text, hierarchy, full_context)
    full_prompt_tokens = message_content_tokens(full_messages, encoding)

    if full_prompt_tokens <= max_prompt_tokens:
        selected = chunks
        messages = full_messages
    else:
        empty_messages = build_c6_messages(table_text, hierarchy, "")
        fixed_tokens = message_content_tokens(empty_messages, encoding)
        available_tokens = max_prompt_tokens - fixed_tokens
        if available_tokens <= 0:
            raise ValueError(
                f"C6 fixed prompt exceeds max_prompt_tokens={max_prompt_tokens}."
            )

        selected = []
        selected_tokens = 0
        proximity_order = sorted(
            chunks,
            key=lambda chunk: (
                abs(chunk["position"] - table_position),
                chunk["position"],
            ),
        )
        for chunk in proximity_order:
            chunk_tokens = len(encoding.encode(chunk["text"]))
            separator_tokens = 2 if selected else 0
            if selected_tokens + separator_tokens + chunk_tokens > available_tokens:
                continue
            selected.append(chunk)
            selected_tokens += separator_tokens + chunk_tokens

        selected.sort(key=lambda chunk: chunk["position"])
        selected_context = "\n\n".join(chunk["text"] for chunk in selected)
        messages = build_c6_messages(table_text, hierarchy, selected_context)
        while selected and message_content_tokens(messages, encoding) > max_prompt_tokens:
            farthest = max(
                range(len(selected)),
                key=lambda index: (
                    abs(selected[index]["position"] - table_position),
                    selected[index]["position"],
                ),
            )
            selected.pop(farthest)
            selected_context = "\n\n".join(chunk["text"] for chunk in selected)
            messages = build_c6_messages(table_text, hierarchy, selected_context)

    prompt_tokens = message_content_tokens(messages, encoding)
    return messages, {
        "same_section_total_chunks": len(chunks),
        "same_section_used_chunks": len(selected),
        "same_section_context_truncated": len(selected) < len(chunks),
        "same_section_full_prompt_tokens": full_prompt_tokens,
        "prompt_content_tokens": prompt_tokens,
        "max_prompt_content_tokens": max_prompt_tokens,
        "token_encoding": encoding.name,
        "context_chunk_ids": [chunk["chunk_id"] for chunk in selected],
    }


def prepare_table(
    table: dict[str, Any],
    ref_texts: dict[str, str],
) -> tuple[str, list[str], list[list[str]], str] | tuple[None, None, None, str]:
    if table.get("label") == "document_index":
        return None, None, None, "document_index"

    matrix, col_flags, row_flags, row_section_flags = grid_to_matrix(table)
    if not matrix or nonempty_count(matrix) == 0:
        return None, None, None, "empty"

    caption = build_caption(table, ref_texts)
    col_header_rows = flag_rows(col_flags)
    row_header_cols = flag_cols(row_flags)
    matrix, row_flags, _, old_to_new = merge_row_sections(
        matrix, row_flags, row_section_flags
    )
    if not matrix:
        return None, None, None, "empty"

    if col_header_rows:
        header_rows = [old_to_new[row] for row in col_header_rows if row in old_to_new]
        normalized = matrix
    elif row_header_cols:
        header_rows = row_header_cols
        normalized = transpose_matrix(matrix)
    else:
        header_rows = []
        normalized = matrix

    headers = merge_header(normalized, header_rows)
    if header_rows:
        rows = normalize_rows(normalized, max(header_rows) + 1)
    else:
        rows = normalize_rows(normalized, 0)
    if not rows:
        return None, None, None, "empty"
    if not headers:
        headers = [""] * len(rows[0])
    if is_suspicious_layout_artifact(caption, headers, rows):
        return None, None, None, "abnormal"
    if not col_header_rows and not row_header_cols:
        return None, None, None, "no_header"
    return caption, headers, rows, "kept"


def load_struct_documents(struct_dir: Path) -> dict[str, dict[str, Any]]:
    documents: dict[str, dict[str, Any]] = {}
    for path in sorted(struct_dir.glob("*.jsonl")):
        rows = load_jsonl(path)
        if not rows:
            continue
        metadata = rows[0].get("metadata", {})
        doc_name = metadata.get("source", {}).get("doc_name") or path.stem
        table_positions: dict[int, int] = {}
        text_by_section: dict[str, list[tuple[int, dict[str, Any]]]] = defaultdict(list)
        for position, row in enumerate(rows):
            row_metadata = row.get("metadata", {})
            container = row_metadata.get("container", {})
            container_type = container.get("type")
            if container_type == "tables":
                table_index = table_index_from_asset_path(container.get("asset_path"))
                if table_index is not None:
                    table_positions[table_index] = position
            elif container_type == "texts" and str(row.get("text", "")).strip():
                section = row_metadata.get("section", {}).get("title", "")
                text_by_section[section].append((position, row))
        documents[normalized_key(doc_name)] = {
            "path": path,
            "doc_name": doc_name,
            "rows": rows,
            "table_positions": table_positions,
            "text_by_section": text_by_section,
        }
    return documents


def context_for_table(
    document: dict[str, Any],
    table_index: int,
    variant: str,
) -> tuple[str, dict[str, Any], str]:
    position = document["table_positions"].get(table_index)
    if position is None:
        raise ValueError(f"Missing struct table: {document['path']} table={table_index}")
    table_row = document["rows"][position]
    metadata = table_row.get("metadata", {})
    section_title = metadata.get("section", {}).get("title", "")
    table_page = page_range(metadata.get("pages", {}).get("range"))
    section_rows = document["text_by_section"].get(section_title, [])
    positions = [item[0] for item in section_rows]
    insertion = bisect.bisect_left(positions, position)
    previous_row = section_rows[insertion - 1][1] if insertion > 0 else None
    next_row = section_rows[insertion][1] if insertion < len(section_rows) else None
    same_page_rows = [
        row
        for _, row in section_rows
        if pages_overlap(
            page_range(row.get("metadata", {}).get("pages", {}).get("range")),
            table_page,
        )
    ]

    hierarchy = section_hierarchy(document["doc_name"], section_title)
    same_page_texts = [str(row.get("text", "")).strip() for row in same_page_rows]
    previous_text = str(previous_row.get("text", "")).strip() if previous_row else ""
    next_text = str(next_row.get("text", "")).strip() if next_row else ""
    context = build_context(
        variant,
        hierarchy,
        same_page_texts,
        previous_text,
        next_text,
    )
    context_metadata = {
        "hierarchy": hierarchy,
        "section_title_original": section_title,
        "table_page_range": metadata.get("pages", {}).get("range", ""),
        "context_chunk_ids": {
            "same_page": [row.get("chunk_id") for row in same_page_rows],
            "previous": previous_row.get("chunk_id") if previous_row else None,
            "next": next_row.get("chunk_id") if next_row else None,
        },
    }
    return context, context_metadata, str(table_row.get("text", "")).strip()


def build_tasks(args: argparse.Namespace) -> tuple[list[dict[str, Any]], dict[str, int]]:
    struct_documents = load_struct_documents(args.struct_dir)
    tasks: list[dict[str, Any]] = []
    stats = Counter()
    global_table_idx = 0

    for docling_path in sorted(args.docling_dir.glob("*.json")):
        doc_key = normalized_key(docling_path.stem)
        document = struct_documents.get(doc_key)
        if document is None:
            raise ValueError(f"No matching struct JSONL for {docling_path}")
        table_dir = args.image_table_dir / document["path"].stem / "tables"
        paired_indices = {
            int(path.stem)
            for path in table_dir.glob("*.md")
            if path.stem.isdigit()
        }
        with docling_path.open("r", encoding="utf-8") as f:
            docling = json.load(f)
        ref_texts = build_ref_text_map(docling)

        for docling_table_index, table in enumerate(docling.get("tables") or []):
            if docling_table_index not in paired_indices:
                continue
            stats["paired_tables"] += 1
            caption, headers, _, reason = prepare_table(table, ref_texts)
            if reason != "kept":
                stats[f"skipped_{reason}"] += 1
                continue

            status = caption_status(caption or "")
            stats["final_tables"] += 1
            stats[status] += 1
            table_idx = global_table_idx
            global_table_idx += 1
            if status == "existing_caption":
                continue

            context, context_metadata, table_text = context_for_table(
                document,
                docling_table_index,
                args.variant,
            )
            if not table_text:
                raise ValueError(
                    f"Empty struct table text: {docling_path.name} table={docling_table_index}"
                )
            if args.variant == "C6":
                table_position = document["table_positions"][docling_table_index]
                section_title = context_metadata["section_title_original"]
                messages, c6_metadata = build_c6_messages_with_budget(
                    table_text=table_text,
                    hierarchy=context_metadata["hierarchy"],
                    section_rows=document["text_by_section"].get(section_title, []),
                    table_position=table_position,
                    model_name=args.model_name,
                    max_prompt_tokens=args.max_prompt_tokens,
                )
                context_metadata["c6"] = c6_metadata
            else:
                messages = build_messages(table_text, headers or [], context)
            prompt_hash = hashlib.sha256(
                json.dumps(messages, ensure_ascii=False, sort_keys=True).encode("utf-8")
            ).hexdigest()
            table_id = f"{normalized_key(document['doc_name'])}:{docling_table_index}"
            tasks.append(
                {
                    "table_id": table_id,
                    "table_idx": table_idx,
                    "document": document["doc_name"],
                    "document_file": docling_path.name,
                    "docling_table_index": docling_table_index,
                    "caption_status": status,
                    "variant": args.variant,
                    "context_metadata": context_metadata,
                    "prompt_hash": prompt_hash,
                    "messages": messages,
                }
            )

    if args.expected_targets and len(tasks) != args.expected_targets:
        raise ValueError(
            f"Expected {args.expected_targets} caption targets, found {len(tasks)}. "
            f"Filter stats: {dict(stats)}"
        )
    return tasks, dict(stats)


def normalize_caption(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json|text)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text).strip()
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            text = str(
                parsed.get("caption")
                or parsed.get("generated_caption")
                or parsed.get("table_caption")
                or ""
            )
    except json.JSONDecodeError:
        pass
    text = text.strip().strip("\"'")
    text = re.sub(
        r"^\s*(?:caption|generated caption)\s*:\s*",
        "",
        text,
        flags=re.IGNORECASE,
    )
    return re.sub(r"\s+", " ", text).strip()


def caption_diagnostics(caption: str) -> dict[str, Any]:
    words = re.findall(r"[A-Za-z0-9_./#()+-]+", caption)
    diagnostics = {
        "word_count": len(words),
        "empty": not bool(caption),
        "too_short": len(words) < 4,
        "too_long": len(words) > 24,
        "contains_markdown_table": caption.lstrip().startswith("|"),
        "has_newline": "\n" in caption,
    }
    diagnostics["valid"] = not any(
        diagnostics[key]
        for key in (
            "empty",
            "too_short",
            "too_long",
            "contains_markdown_table",
            "has_newline",
        )
    )
    return diagnostics


def post_json_with_retries(
    url: str,
    api_key: str,
    body: dict[str, Any],
    timeout_sec: int,
    max_retries: int,
    retry_sleep_sec: float,
) -> dict[str, Any]:
    payload = json.dumps(body).encode("utf-8")
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}
    last_error: Exception | None = None
    for attempt in range(max_retries + 1):
        request = urllib.request.Request(url=url, data=payload, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=timeout_sec) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code not in RETRYABLE_HTTP_CODES or attempt >= max_retries:
                detail = exc.read().decode("utf-8", errors="replace")
                raise RuntimeError(f"HTTP {exc.code}: {detail[:500]}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            last_error = exc
            if attempt >= max_retries:
                raise RuntimeError(str(exc)) from exc
        delay = retry_sleep_sec * (2**attempt) + random.uniform(0.0, 0.5)
        time.sleep(delay)
    raise RuntimeError(str(last_error))


def run_task(
    task: dict[str, Any],
    args: argparse.Namespace,
    api_key: str,
) -> dict[str, Any]:
    started = time.perf_counter()
    base = {
        key: task[key]
        for key in (
            "table_id",
            "table_idx",
            "document",
            "document_file",
            "docling_table_index",
            "caption_status",
            "variant",
            "context_metadata",
            "prompt_hash",
        )
    }
    try:
        response = post_json_with_retries(
            args.base_url.rstrip("/") + "/chat/completions",
            api_key,
            {
                "model": args.model_name,
                "temperature": args.temperature,
                "max_tokens": args.max_tokens,
                "messages": task["messages"],
                "response_format": {"type": "json_object"},
                # 로컬 Gemma-4 사고 모드 차단 (원격 OpenAI 는 이 키를 무시한다)
                **({} if "api.openai.com" in args.base_url
                   else {"chat_template_kwargs": {"enable_thinking": False}}),
            },
            args.timeout_sec,
            args.max_retries,
            args.retry_sleep_sec,
        )
        raw = response["choices"][0]["message"]["content"]
        caption = normalize_caption(raw)
        diagnostics = caption_diagnostics(caption)
        usage = response.get("usage", {})
        return {
            **base,
            "status": "ok" if diagnostics["valid"] else "invalid",
            "generated_caption": caption,
            "raw_response": raw,
            "diagnostics": diagnostics,
            "usage": {
                "prompt_tokens": int(usage.get("prompt_tokens", 0) or 0),
                "completion_tokens": int(usage.get("completion_tokens", 0) or 0),
                "total_tokens": int(usage.get("total_tokens", 0) or 0),
            },
            "model_name": args.model_name,
            "elapsed_sec": round(time.perf_counter() - started, 3),
        }
    except Exception as exc:
        return {
            **base,
            "status": "error",
            "error": str(exc),
            "model_name": args.model_name,
            "elapsed_sec": round(time.perf_counter() - started, 3),
        }


def completed_prompt_keys(path: Path) -> set[tuple[str, str]]:
    if not path.exists():
        return set()
    completed = set()
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("status") != "ok":
                continue
            if not row.get("diagnostics", {}).get("valid", False):
                continue
            completed.add((str(row.get("table_id")), str(row.get("prompt_hash"))))
    return completed


def estimate_tokens(tasks: list[dict[str, Any]], model_name: str) -> dict[str, Any]:
    try:
        import tiktoken
    except ImportError:
        return {"available": False, "reason": "tiktoken is not installed"}
    encoding = tiktoken.encoding_for_model(model_name)
    counts = [
        sum(len(encoding.encode(message["content"])) for message in task["messages"])
        for task in tasks
    ]
    counts.sort()
    return {
        "available": True,
        "encoding": encoding.name,
        "total_content_tokens": sum(counts),
        "mean_content_tokens": round(sum(counts) / len(counts), 2),
        "median_content_tokens": counts[len(counts) // 2],
        "max_content_tokens": counts[-1],
    }


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Generate contextual table captions for one C1-C6 experiment."
    )
    parser.add_argument("--variant", required=True, choices=VARIANTS)
    parser.add_argument("--docling-dir", type=Path, default=DEFAULT_DOCLING_DIR)
    parser.add_argument("--image-table-dir", type=Path, default=DEFAULT_IMAGE_TABLE_DIR)
    parser.add_argument("--struct-dir", type=Path, default=DEFAULT_STRUCT_DIR)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--model-name", default=DEFAULT_MODEL)
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--workers", type=int, default=64)
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--max-tokens", type=int, default=80)
    parser.add_argument("--max-prompt-tokens", type=int, default=120000)
    parser.add_argument("--timeout-sec", type=int, default=120)
    parser.add_argument("--max-retries", type=int, default=3)
    parser.add_argument("--retry-sleep-sec", type=float, default=2.0)
    parser.add_argument("--progress-every", type=int, default=100)
    parser.add_argument("--expected-targets", type=int, default=6182)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-resume", action="store_true")
    return parser


def main() -> int:
    args = build_arg_parser().parse_args()
    variant_dir = args.output_dir / args.variant
    results_path = variant_dir / "caption_results.jsonl"
    summary_path = variant_dir / "summary.json"
    preview_path = variant_dir / "request_preview.jsonl"

    started = time.perf_counter()
    tasks, filter_stats = build_tasks(args)
    token_estimate = estimate_tokens(tasks, args.model_name)
    write_jsonl(
        preview_path,
        [
            {
                **{
                    key: task[key]
                    for key in (
                        "table_id",
                        "table_idx",
                        "document",
                        "docling_table_index",
                        "caption_status",
                        "variant",
                        "context_metadata",
                        "prompt_hash",
                    )
                },
                "messages": task["messages"],
            }
            for task in tasks[:5]
        ],
    )

    initial_summary = {
        "variant": args.variant,
        "model_name": args.model_name,
        "workers": args.workers,
        "filter_stats": filter_stats,
        "caption_targets": len(tasks),
        "token_estimate": token_estimate,
        "results_jsonl": str(results_path),
        "request_preview_jsonl": str(preview_path),
        "dry_run": args.dry_run,
    }
    if args.dry_run:
        initial_summary["elapsed_sec"] = round(time.perf_counter() - started, 3)
        write_json(summary_path, initial_summary)
        print(json.dumps(initial_summary, ensure_ascii=False, indent=2))
        return 0

    api_key = os.getenv("OPENAI_API_KEY") or os.getenv("LLM_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY or LLM_API_KEY is required.")

    completed = set() if args.no_resume else completed_prompt_keys(results_path)
    pending = [
        task
        for task in tasks
        if (task["table_id"], task["prompt_hash"]) not in completed
    ]
    resumed = len(tasks) - len(pending)
    if args.limit is not None:
        pending = pending[: args.limit]

    run_stats = Counter()
    run_stats["pending"] = len(pending)
    run_stats["resumed"] = resumed
    variant_dir.mkdir(parents=True, exist_ok=True)
    progress_every = max(1, args.progress_every)

    with results_path.open("a", encoding="utf-8") as output:
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=max(1, args.workers)
        ) as executor:
            futures = [
                executor.submit(run_task, task, args, api_key)
                for task in pending
            ]
            for completed_count, future in enumerate(
                concurrent.futures.as_completed(futures),
                start=1,
            ):
                result = future.result()
                output.write(json.dumps(result, ensure_ascii=False) + "\n")
                output.flush()
                run_stats[result["status"]] += 1
                usage = result.get("usage", {})
                for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                    run_stats[key] += int(usage.get(key, 0) or 0)
                if completed_count % progress_every == 0 or completed_count == len(pending):
                    elapsed = time.perf_counter() - started
                    print(
                        json.dumps(
                            {
                                "variant": args.variant,
                                "completed": completed_count,
                                "pending": len(pending),
                                "elapsed_sec": round(elapsed, 1),
                                "run_stats": dict(run_stats),
                            },
                            ensure_ascii=False,
                        ),
                        flush=True,
                    )

    summary = {
        **initial_summary,
        "dry_run": False,
        "run_stats": dict(run_stats),
        "elapsed_sec": round(time.perf_counter() - started, 3),
    }
    write_json(summary_path, summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 1 if run_stats["error"] or run_stats["invalid"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
