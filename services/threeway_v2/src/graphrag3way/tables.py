"""Table branch preprocessing: Docling tables -> C5 contextual captions -> multi-page merge -> recaption.

Orchestrates the vendored TableQA experiment scripts (07, 08, 16, 17, 18). Two local-model fixes:
* caption validation failures are retried with the reason fed back (a 3-word caption from a
  local model used to abort the whole index on the first table);
* oversized merged tables are row-truncated to fit the local context window.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from . import settings, timing
from .io import load_jsonl, load_script, write_jsonl

EXP = settings.VENDOR / "TableQA" / "experiments"


def _retry_hint(diag: dict) -> str:
    if diag.get("empty"):
        return "Your previous reply was empty."
    if diag.get("too_short") or diag.get("too_long"):
        return (f"Your previous caption had {diag.get('word_count')} words. "
                f"It MUST have between 4 and 24 words.")
    if diag.get("contains_markdown_table"):
        return "Your previous reply was a markdown table. Return only a caption sentence."
    if diag.get("has_newline"):
        return "Your previous caption contained a newline. Return a single line."
    return "Your previous caption was rejected."


def _ok(row: dict) -> bool:
    return row.get("status") == "ok" and bool((row.get("diagnostics") or {}).get("valid"))


def _run_with_retry(module, task: dict, args, api_key: str) -> dict:
    row = module.run_task(task, args, api_key)
    for n in range(1, max(1, settings.CAPTION_ATTEMPTS)):
        if _ok(row):
            break
        diag = row.get("diagnostics") or {}
        why = _retry_hint(diag) if diag else f"Your previous attempt failed: {str(row.get('error') or '')[:200]}"
        retry = dict(task, messages=list(task["messages"]) + [
            {"role": "assistant", "content": str(row.get("caption", ""))},
            {"role": "user", "content": why + ' Reply again with ONLY the JSON object {"caption": "..."}, '
                                              "4 to 24 words, one line."}])
        print(f"[tables] caption retry {n}/{settings.CAPTION_ATTEMPTS - 1}: {diag or why}", flush=True)
        row = module.run_task(retry, args, api_key)
        row["prompt_hash"] = task["prompt_hash"]   # keep the original hash so the resume cache matches
    return row


def _complete(module, tasks: list[dict], out: Path, args, key: str, workers: int) -> list[dict]:
    """Run caption tasks with resume: rows already valid in `out` (same key + prompt hash) are reused."""
    ident = lambda r: (str(r[key]), str(r["prompt_hash"]))   # noqa: E731
    done = {ident(r): r for r in (load_jsonl(out) if out.exists() else []) if _ok(r)}
    todo = [t for t in tasks if ident(t) not in done]
    if todo:
        api_key = os.getenv("OPENAI_API_KEY") or os.getenv("LLM_API_KEY") or "local"
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("a", encoding="utf-8") as f, concurrent.futures.ThreadPoolExecutor(workers) as pool:
            for fut in concurrent.futures.as_completed(
                    [pool.submit(_run_with_retry, module, t, args, api_key) for t in todo]):
                row = fut.result()
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
                f.flush()
                if not _ok(row):
                    raise RuntimeError(f"caption failed for {row.get(key)}: "
                                       f"{row.get('error', row.get('diagnostics'))}")
                done[ident(row)] = row
    missing = [t for t in tasks if ident(t) not in done]
    if missing:
        raise RuntimeError(f"missing valid captions: {len(missing)}")
    return [done[ident(t)] for t in tasks]


def _truncate_render(module, max_tokens: int) -> None:
    """Wrap `module.render_table` so that tables over `max_tokens` keep only the rows that fit."""
    import tiktoken
    enc, original = tiktoken.get_encoding("cl100k_base"), module.render_table

    def render(table):
        text = original(table)
        if len(enc.encode(text)) <= max_tokens:
            return text
        lines = text.split("\n")
        head, kept, used = lines[:2], [], len(enc.encode("\n".join(lines[:2])))
        for line in lines[2:]:
            used += len(enc.encode(line)) + 1
            if used > max_tokens:
                break
            kept.append(line)
        omitted = len(lines) - len(head) - len(kept)
        print(f"[tables] truncated render: {omitted} rows omitted", flush=True)
        return "\n".join(head + kept + [f"... ({omitted} more rows omitted for length)"])

    module.render_table = render


def prepare_tables(docling_dir: Path, markdown_dir: Path, struct_dir: Path, out_dir: Path,
                   workers: int = 8) -> Path:
    """Returns the path of the final table JSONL (one row per logical table)."""
    model = settings.LLM_MODEL
    caption = load_script("tqa_07", EXP / "07_generate_contextual_table_captions.py")
    assembler = load_script("tqa_08", EXP / "08_build_caption_variant_schemas.py")
    recaption = load_script("tqa_18", EXP / "18_generate_merged_table_captions.py")

    # 1. C5 captions for every Docling table
    c5 = out_dir / "caption" / "C5"
    args = argparse.Namespace(variant="C5", docling_dir=docling_dir, image_table_dir=markdown_dir,
                              struct_dir=struct_dir, model_name=model, expected_targets=0,
                              base_url=settings.LLM_BASE_URL, temperature=0.0, max_tokens=80,
                              timeout_sec=120, max_retries=3, retry_sleep_sec=2.0)
    tasks, _ = caption.build_tasks(args)
    with timing.stage("tables.caption"):                  # LLM, 1 call per table (+ retries)
        captions = _complete(caption, tasks, c5 / "caption_results.jsonl", args, "table_id", workers)
    t_merge = time.perf_counter()
    base, _ = assembler.build_base_tables(docling_dir, markdown_dir)
    tables, _, _ = assembler.merge_variant(base, {int(r["table_idx"]): r for r in captions}, "C5")
    write_jsonl(c5 / "final_tables.jsonl", tables)

    # 2. merge tables split across pages (same header, consecutive pages, no prose between)
    for script, extra in (("16_analyze_multipage_table_merge_candidates.py",
                           ["--docling-dir", docling_dir, "--struct-dir", struct_dir,
                            "--output-dir", out_dir / "merge_analysis"]),
                          ("17_merge_multipage_tables.py",
                           ["--analysis-json", out_dir / "merge_analysis" / "summary.json",
                            "--output-dir", out_dir / "merge"])):
        subprocess.run([sys.executable, str(EXP / script),
                        "--tables-jsonl", str(c5 / "final_tables.jsonl"), *map(str, extra)], check=True)
    merged = load_jsonl(out_dir / "merge" / "merged_tables.jsonl")
    timing.add("tables.merge", time.perf_counter() - t_merge)

    # 3. recaption merged tables
    final = out_dir / "final"
    final.mkdir(parents=True, exist_ok=True)
    _truncate_render(recaption, settings.CAPTION_MAX_TABLE_TOKENS)
    pending = any(r["metadata"].get("caption_source") == "pending_regeneration_after_merge" for r in merged)
    tasks = recaption.build_tasks(merged, recaption.load_struct_documents(struct_dir), model, 100000)[0] \
        if pending else []
    if not tasks:
        write_jsonl(final / "final_tables.jsonl", merged)
        write_jsonl(final / "final_schema.jsonl", [
            {"table_schema": f"Caption: {r['caption']}; Headers: {r['table']['header']};",
             "source_table_idx": r.get("source_table_idx"), "table_idx": r["table_idx"]}
            for r in merged])
        return final / "final_tables.jsonl"
    args = argparse.Namespace(model_name=model, base_url=settings.LLM_BASE_URL, temperature=0.0,
                              max_tokens=80, timeout_sec=180, max_retries=3)
    with timing.stage("tables.recaption"):                # LLM, 1 call per merged table
        rows = _complete(recaption, tasks, final / "caption_results.jsonl", args, "table_idx", workers)
    write_jsonl(final / "caption_results_current.jsonl", rows)
    recaption.finalize_outputs(merged, final / "caption_results_current.jsonl", final)
    return final / "final_tables.jsonl"
