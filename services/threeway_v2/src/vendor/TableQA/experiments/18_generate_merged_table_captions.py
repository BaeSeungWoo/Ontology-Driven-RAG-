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
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


MAIN_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = MAIN_DIR.parent
DEFAULT_TABLES_JSONL = (
    MAIN_DIR / "outputs/multipage_table_merge_C5_exact/merged_tables.jsonl"
)
DEFAULT_STRUCT_DIR = REPO_DIR / "MMGR/input/struct"
DEFAULT_OUTPUT_DIR = MAIN_DIR / "outputs/multipage_table_caption_C5_exact"
DEFAULT_MODEL = "gpt-4o-mini"
DEFAULT_BASE_URL = "https://api.openai.com/v1"
RETRYABLE_HTTP_CODES = {408, 409, 429, 500, 502, 503, 504}

FEW_SHOT_EXAMPLES = [
    (
        "R0 | C0: Item | C1: I/O Link | C2: I/O Link i\n"
        "R1 | C0: Transfer speed | C1: 1 Mbps | C2: 10 Mbps\n"
        "R2 | C0: Number of occupied groups | C1: 1 group | C2: 1 to 16 groups",
        "Specification comparison of the I/O Link i and I/O Link",
    ),
    (
        "R0 | C0: Channel | C1: I/O Link | C2: I/O Link i\n"
        "R1 | C0: Channel 1 | C1: Available | C2: Available\n"
        "R2 | C0: Channel 2 | C1: Not available | C2: Available",
        "Number of channels available for the I/O Link i and I/O Link",
    ),
    (
        "R0 | C0: Address | C1: #7 | C2: #6 | C3: #5\n"
        "R1 | C0: Channel 1 | C1: Status alarm | C2: Reserved | C3: System relay\n"
        "R2 | C0: Channel 2 | C1: Status alarm | C2: Reserved | C3: System relay",
        "System relay area related to a status alarm address map",
    ),
    (
        "R0 | C0: Number of points | C1: 16 points (per module)\n"
        "R1 | C0: Rated load voltage | C1: 24 VDC\n"
        "R2 | C0: Maximum load current | C1: 0.2 A/point",
        "DO (output signal specifications)",
    ),
    (
        "R0 | C0: Parameter number | C1: Setting of Input by Incremental value | "
        "C2: Setting of Input by Total value | C3: Description\n"
        "R1 | C0: 3620 | C1: 0 | C2: 1 | C3: Compensation value input method\n"
        "R2 | C0: 3621 | C1: 0 | C2: 1 | C3: Compensation point setting",
        "Parameter setting of bi-directional pitch error compensation",
    ),
    (
        "R0 | C0: Parameter No. | C1: Value | C2: Content\n"
        "R1 | C0: 1023 | C1: 1 | C2: Axis setting\n"
        "R2 | C0: 1023 | C1: 2 | C2: Axis setting",
        "Parameter setting example",
    ),
]


def normalized_key(value: str) -> str:
    value = re.sub(r"^output_result_", "", str(value))
    value = re.sub(r"\.jsonl?$", "", value)
    return re.sub(r"[^a-z0-9]+", "", value.lower())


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


def table_index_from_asset_path(asset_path: Any) -> int | None:
    match = re.search(r"/tables/(\d+)\.md$", str(asset_path or ""))
    return int(match.group(1)) if match else None


def section_hierarchy(doc_name: str, section_title: str) -> str:
    parts = [part.strip() for part in section_title.split(" > ") if part.strip()]
    section_parts = parts[1:] if len(parts) > 1 else []
    return " > ".join([doc_name, *section_parts])


def load_struct_documents(struct_dir: Path) -> dict[str, dict[str, Any]]:
    documents: dict[str, dict[str, Any]] = {}
    for path in sorted(struct_dir.glob("*.jsonl")):
        rows = load_jsonl(path)
        if not rows:
            continue
        metadata = rows[0].get("metadata") or {}
        doc_name = str((metadata.get("source") or {}).get("doc_name") or path.stem)
        table_positions: dict[int, int] = {}
        text_by_section: dict[str, list[tuple[int, dict[str, Any]]]] = defaultdict(list)
        for position, row in enumerate(rows):
            row_metadata = row.get("metadata") or {}
            container = row_metadata.get("container") or {}
            if container.get("type") == "tables":
                table_index = table_index_from_asset_path(container.get("asset_path"))
                if table_index is not None:
                    table_positions[table_index] = position
            elif container.get("type") == "texts" and str(row.get("text") or "").strip():
                section = str((row_metadata.get("section") or {}).get("title") or "")
                text_by_section[section].append((position, row))
        documents[normalized_key(doc_name)] = {
            "doc_name": doc_name,
            "path": path,
            "rows": rows,
            "table_positions": table_positions,
            "text_by_section": text_by_section,
        }
    return documents


def merged_context(
    document: dict[str, Any], source_docling_indices: list[int]
) -> tuple[str, dict[str, Any]]:
    positions = [
        document["table_positions"][index]
        for index in source_docling_indices
        if index in document["table_positions"]
    ]
    if len(positions) != len(source_docling_indices):
        missing = sorted(set(source_docling_indices) - set(document["table_positions"]))
        raise ValueError(f"Missing struct table indices: {missing}")
    first_position = min(positions)
    last_position = max(positions)
    first_row = document["rows"][first_position]
    first_metadata = first_row.get("metadata") or {}
    section_title = str((first_metadata.get("section") or {}).get("title") or "")
    section_texts = document["text_by_section"].get(section_title, [])
    text_positions = [position for position, _ in section_texts]
    before_index = bisect.bisect_left(text_positions, first_position)
    after_index = bisect.bisect_right(text_positions, last_position)
    previous_row = section_texts[before_index - 1][1] if before_index > 0 else None
    next_row = section_texts[after_index][1] if after_index < len(section_texts) else None
    hierarchy = section_hierarchy(document["doc_name"], section_title)
    previous_text = str(previous_row.get("text") or "").strip() if previous_row else ""
    next_text = str(next_row.get("text") or "").strip() if next_row else ""
    parts = [hierarchy]
    if previous_text:
        parts.extend(["Text immediately before the table:", previous_text])
    if next_text:
        parts.extend(["Text immediately after the table:", next_text])
    return "\n\n".join(parts), {
        "hierarchy": hierarchy,
        "section_title_original": section_title,
        "previous_chunk_id": previous_row.get("chunk_id") if previous_row else None,
        "next_chunk_id": next_row.get("chunk_id") if next_row else None,
    }


def render_table(table: dict[str, Any]) -> str:
    rendered = []
    for row_index, row in enumerate([table["header"], *table["rows"]]):
        cells = " | ".join(
            f"C{column_index}: {value}" for column_index, value in enumerate(row)
        )
        rendered.append(f"R{row_index} | {cells}")
    return "\n".join(rendered)


def render_examples() -> str:
    lines = ["Examples of the desired caption style:"]
    for index, (table_text, caption) in enumerate(FEW_SHOT_EXAMPLES, start=1):
        lines.extend(
            [
                "",
                f"Example {index} table text:",
                "```text",
                table_text,
                "```",
                f'Example {index} output: {{"caption": {json.dumps(caption)}}}',
            ]
        )
    return "\n".join(lines)


def build_messages(table_text: str, context: str) -> list[dict[str, str]]:
    prompt = "\n".join(
        [
            "You are generating a concise caption for a technical manual table.",
            "",
            "The table may be reconstructed from consecutive page fragments of one logical table.",
            "Table notation:",
            "- Each line is one table row.",
            "- R means row index and C means column index.",
            "- The R/C labels are structural coordinates only. Do not mention them in the caption.",
            "",
            "Requirements:",
            "- Use only the table and supplied context.",
            "- Describe the merged table as one table, not as page fragments.",
            "- Use the context only to disambiguate the table's subject and meaning.",
            "- Do not invent parameter numbers, signal names, model names, units, or functions.",
            "- Return only a JSON object with one key: caption.",
            "- Keep the caption between 4 and 24 words.",
            "- Make the caption direct, specific, and caption-like.",
            "- Do not copy rows, coordinates, separators, or raw cells as the answer.",
            "",
            'Expected output format: {"caption": "one concise table caption"}',
            "",
            render_examples(),
            "",
            "Document and section context:",
            context,
            "",
            "Merged table:",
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
                "Generate faithful, concise captions for technical manual tables. "
                "Treat consecutive page fragments as one merged table. "
                "Return only valid JSON with key caption."
            ),
        },
        {"role": "user", "content": prompt},
    ]


def normalize_caption(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json|text)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text).strip()
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            text = str(parsed.get("caption") or "")
    except json.JSONDecodeError:
        pass
    text = re.sub(r"^\s*(?:caption|generated caption)\s*:\s*", "", text, flags=re.I)
    return re.sub(r"\s+", " ", text.strip().strip("\"'"))


def caption_diagnostics(caption: str) -> dict[str, Any]:
    words = re.findall(r"[A-Za-z0-9_./#()+-]+", caption)
    return {
        "valid": bool(caption) and 4 <= len(words) <= 24 and "\n" not in caption,
        "word_count": len(words),
        "empty": not bool(caption),
        "too_short": len(words) < 4,
        "too_long": len(words) > 24,
        "has_newline": "\n" in caption,
    }


def post_json_with_retries(
    url: str,
    api_key: str,
    body: dict[str, Any],
    timeout_sec: int,
    max_retries: int,
) -> dict[str, Any]:
    payload = json.dumps(body).encode("utf-8")
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}
    for attempt in range(max_retries + 1):
        request = urllib.request.Request(url, data=payload, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=timeout_sec) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code not in RETRYABLE_HTTP_CODES or attempt >= max_retries:
                detail = exc.read().decode("utf-8", errors="replace")
                raise RuntimeError(f"HTTP {exc.code}: {detail[:500]}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            if attempt >= max_retries:
                raise RuntimeError(str(exc)) from exc
        time.sleep(2.0 * (2**attempt) + random.uniform(0.0, 0.5))
    raise RuntimeError("Request failed")


def completed_keys(path: Path) -> set[tuple[int, str]]:
    if not path.exists():
        return set()
    completed = set()
    for row in load_jsonl(path):
        if row.get("status") == "ok" and row.get("diagnostics", {}).get("valid"):
            completed.add((int(row["table_idx"]), str(row["prompt_hash"])))
    return completed


def run_task(task: dict[str, Any], args: argparse.Namespace, api_key: str) -> dict[str, Any]:
    started = time.perf_counter()
    base = {key: task[key] for key in task if key != "messages"}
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
                # 로컬 Gemma-4 사고 모드 차단 (07 과 동일)
                **({} if "api.openai.com" in args.base_url
                   else {"chat_template_kwargs": {"enable_thinking": False}}),
            },
            args.timeout_sec,
            args.max_retries,
        )
        raw = response["choices"][0]["message"]["content"]
        caption = normalize_caption(raw)
        diagnostics = caption_diagnostics(caption)
        usage = response.get("usage") or {}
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
            "elapsed_sec": round(time.perf_counter() - started, 3),
        }
    except Exception as exc:
        return {
            **base,
            "status": "error",
            "error": str(exc),
            "elapsed_sec": round(time.perf_counter() - started, 3),
        }


def build_tasks(
    tables: list[dict[str, Any]],
    struct_documents: dict[str, dict[str, Any]],
    model_name: str,
    max_prompt_tokens: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    import tiktoken

    # ⚠ `encoding_for_model` 은 OpenAI 모델명만 안다 — 로컬 모델명(`gemma4`)을 주면
    #   KeyError 로 죽는다(실측: 표 512개 병합까지 끝낸 뒤 여기서 색인 전체가 중단).
    #   이 인코더는 **프롬프트 토큰 예산 추정**에만 쓰이므로(아래 max_prompt_tokens 비교)
    #   정확한 토크나이저일 필요가 없다. 모르는 모델이면 cl100k_base 로 근사한다.
    try:
        encoding = tiktoken.encoding_for_model(model_name)
    except KeyError:
        encoding = tiktoken.get_encoding("cl100k_base")
    tasks = []
    token_counts = []
    for row in tables:
        metadata = row["metadata"]
        if metadata.get("caption_source") != "pending_regeneration_after_merge":
            continue
        document = struct_documents.get(normalized_key(metadata["document_file"]))
        if document is None:
            raise ValueError(f"No struct document for {metadata['document_file']}")
        source_indices = [
            int(value) for value in metadata["merge"]["source_docling_table_indices"]
        ]
        context, context_metadata = merged_context(document, source_indices)
        messages = build_messages(render_table(row["table"]), context)
        prompt_tokens = sum(len(encoding.encode(message["content"])) for message in messages)
        if prompt_tokens > max_prompt_tokens:
            raise ValueError(
                f"Prompt exceeds token budget: table_idx={row['table_idx']} "
                f"tokens={prompt_tokens} limit={max_prompt_tokens}"
            )
        prompt_hash = hashlib.sha256(
            json.dumps(messages, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        tasks.append(
            {
                "table_idx": int(row["table_idx"]),
                "document": metadata["document"],
                "document_file": metadata["document_file"],
                "page_range": metadata["page_range"],
                "source_table_indices": metadata["merge"]["source_table_indices"],
                "source_docling_table_indices": source_indices,
                "context_metadata": context_metadata,
                "prompt_hash": prompt_hash,
                "prompt_content_tokens": prompt_tokens,
                "model_name": model_name,
                "messages": messages,
            }
        )
        token_counts.append(prompt_tokens)
    token_counts.sort()
    return tasks, {
        "encoding": encoding.name,
        "total_content_tokens": sum(token_counts),
        "mean_content_tokens": round(sum(token_counts) / len(token_counts), 2),
        "median_content_tokens": token_counts[len(token_counts) // 2],
        "max_content_tokens": token_counts[-1],
    }


def finalize_outputs(
    tables: list[dict[str, Any]],
    results_path: Path,
    output_dir: Path,
) -> dict[str, Any]:
    valid_results: dict[int, dict[str, Any]] = {}
    for result in load_jsonl(results_path):
        if result.get("status") != "ok" or not result.get("diagnostics", {}).get("valid"):
            continue
        valid_results[int(result["table_idx"])] = result

    targets = {
        int(row["table_idx"])
        for row in tables
        if row["metadata"].get("caption_source") == "pending_regeneration_after_merge"
    }
    missing = sorted(targets - set(valid_results))
    if missing:
        raise ValueError(f"Missing valid captions for {len(missing)} tables: {missing[:20]}")

    final_tables = []
    schemas = []
    for source in tables:
        row = json.loads(json.dumps(source, ensure_ascii=False))
        table_idx = int(row["table_idx"])
        if table_idx in valid_results:
            row["caption"] = valid_results[table_idx]["generated_caption"]
            row["metadata"]["caption_source"] = "generated_after_merge"
            row["metadata"]["caption_variant"] = "C5_merged_exact"
            row["metadata"]["caption_prompt_hash"] = valid_results[table_idx][
                "prompt_hash"
            ]
        final_tables.append(row)
        schemas.append(
            {
                "table_schema": (
                    f"Caption: {row['caption']}; Headers: {row['table']['header']};"
                ),
                "source_table_idx": row.get("source_table_idx"),
                "table_idx": table_idx,
            }
        )
    write_jsonl(output_dir / "final_tables.jsonl", final_tables)
    write_jsonl(output_dir / "final_schema.jsonl", schemas)
    return {
        "final_tables": len(final_tables),
        "generated_captions_applied": len(targets),
        "final_tables_jsonl": str(output_dir / "final_tables.jsonl"),
        "final_schema_jsonl": str(output_dir / "final_schema.jsonl"),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tables-jsonl", type=Path, default=DEFAULT_TABLES_JSONL)
    parser.add_argument("--struct-dir", type=Path, default=DEFAULT_STRUCT_DIR)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--model-name", default=DEFAULT_MODEL)
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--workers", type=int, default=64)
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--max-tokens", type=int, default=80)
    parser.add_argument("--max-prompt-tokens", type=int, default=100000)
    parser.add_argument("--timeout-sec", type=int, default=180)
    parser.add_argument("--max-retries", type=int, default=3)
    parser.add_argument("--progress-every", type=int, default=50)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-resume", action="store_true")
    args = parser.parse_args()

    started = time.perf_counter()
    tables = load_jsonl(args.tables_jsonl)
    struct_documents = load_struct_documents(args.struct_dir)
    tasks, token_estimate = build_tasks(
        tables, struct_documents, args.model_name, args.max_prompt_tokens
    )
    if len(tasks) != 373:
        raise ValueError(f"Expected 373 caption targets, found {len(tasks)}")

    args.output_dir.mkdir(parents=True, exist_ok=True)
    results_path = args.output_dir / "caption_results.jsonl"
    preview_path = args.output_dir / "request_preview.jsonl"
    write_jsonl(
        preview_path,
        [{**task, "messages": task["messages"]} for task in tasks[:5]],
    )
    summary = {
        "model_name": args.model_name,
        "workers": args.workers,
        "caption_targets": len(tasks),
        "token_estimate": token_estimate,
        "results_jsonl": str(results_path),
        "request_preview_jsonl": str(preview_path),
        "dry_run": args.dry_run,
    }
    if args.dry_run:
        summary["elapsed_sec"] = round(time.perf_counter() - started, 3)
        write_json(args.output_dir / "summary.json", summary)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    api_key = os.getenv("OPENAI_API_KEY") or os.getenv("LLM_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY or LLM_API_KEY is required")
    completed = set() if args.no_resume else completed_keys(results_path)
    pending = [
        task
        for task in tasks
        if (task["table_idx"], task["prompt_hash"]) not in completed
    ]
    summary["resumed"] = len(tasks) - len(pending)
    summary["pending"] = len(pending)
    run_stats = Counter()
    with results_path.open("a", encoding="utf-8") as output:
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as executor:
            futures = [executor.submit(run_task, task, args, api_key) for task in pending]
            for completed_count, future in enumerate(
                concurrent.futures.as_completed(futures), start=1
            ):
                result = future.result()
                output.write(json.dumps(result, ensure_ascii=False) + "\n")
                output.flush()
                run_stats[result["status"]] += 1
                usage = result.get("usage") or {}
                run_stats["prompt_tokens"] += int(usage.get("prompt_tokens", 0))
                run_stats["completion_tokens"] += int(usage.get("completion_tokens", 0))
                if completed_count % args.progress_every == 0 or completed_count == len(pending):
                    elapsed = time.perf_counter() - started
                    print(
                        f"[progress] {completed_count}/{len(pending)} "
                        f"ok={run_stats['ok']} invalid={run_stats['invalid']} "
                        f"error={run_stats['error']} elapsed_sec={elapsed:.1f}",
                        flush=True,
                    )

    summary["run_stats"] = dict(run_stats)
    summary.update(finalize_outputs(tables, results_path, args.output_dir))
    summary["elapsed_sec"] = round(time.perf_counter() - started, 3)
    write_json(args.output_dir / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
