#!/usr/bin/env python3

from __future__ import annotations

import argparse
import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

import numpy as np
import tiktoken
from openai import OpenAI
from tqdm import tqdm

from common import MAIN_DIR, REPO_DIR, load_jsonl, write_json


DEFAULT_TABLES = (
    REPO_DIR / "TableQA/outputs/multipage_table_caption_C5_exact/final_tables.jsonl"
)
DEFAULT_TABLE_QUESTIONS = (
    REPO_DIR
    / "TableQA/outputs/multipage_table_qa_rebuild_C5_exact/deduplicated/"
    "qa_dataset_unique_questions_only.jsonl"
)
DEFAULT_TEXT_QUESTIONS = (
    MAIN_DIR / "outputs/merged_gamma_free/query_seeds/text/questions.jsonl"
)
DEFAULT_OUTPUT_DIR = MAIN_DIR / "outputs/openai_embedding_comparison"


def table_schema(row: dict[str, Any]) -> str:
    caption = row.get("caption", "")
    headers = row.get("table", {}).get("header", [])
    return f"Table Caption: {caption} | Table Headers: {headers}"


def hash_texts(texts: list[str]) -> str:
    digest = hashlib.sha256()
    for text in texts:
        encoded = text.encode("utf-8")
        digest.update(len(encoded).to_bytes(8, byteorder="big"))
        digest.update(encoded)
    return digest.hexdigest()


def l2_normalize(values: np.ndarray) -> np.ndarray:
    values = np.asarray(values, dtype=np.float32)
    norms = np.linalg.norm(values, axis=1, keepdims=True)
    if np.any(~np.isfinite(norms)) or np.any(norms <= 0):
        raise ValueError("Embedding batch contains a non-finite or zero-length vector")
    return values / norms


def token_counts(texts: list[str], model_name: str) -> list[int]:
    try:
        encoding = tiktoken.encoding_for_model(model_name)
    except KeyError:
        encoding = tiktoken.get_encoding("cl100k_base")
    return [len(encoding.encode(text)) for text in texts]


def validate_final(
    embedding_path: Path,
    metadata_path: Path,
    expected: dict[str, Any],
) -> dict[str, Any] | None:
    if not embedding_path.exists() and not metadata_path.exists():
        return None
    if not embedding_path.exists() or not metadata_path.exists():
        raise RuntimeError(
            f"Incomplete final output: {embedding_path} / {metadata_path}"
        )
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    for key, value in expected.items():
        if metadata.get(key) != value:
            raise ValueError(
                f"Existing {embedding_path.name} metadata differs at {key}: "
                f"{metadata.get(key)!r} != {value!r}"
            )
    embeddings = np.load(embedding_path, mmap_mode="r")
    expected_shape = (expected["rows"], expected["dimensions"])
    if embeddings.shape != expected_shape:
        raise ValueError(
            f"Existing {embedding_path.name} shape {embeddings.shape} != {expected_shape}"
        )
    if not np.isfinite(embeddings).all():
        raise ValueError(f"Existing {embedding_path.name} contains NaN or infinity")
    return metadata


def encode_dataset(
    client: OpenAI,
    output_dir: Path,
    name: str,
    texts: list[str],
    source: Path,
    model_name: str,
    dimensions: int,
    batch_size: int,
    price_per_million_tokens: float,
) -> dict[str, Any]:
    text_hash = hash_texts(texts)
    counts = token_counts(texts, model_name)
    expected = {
        "dataset": name,
        "source": str(source.resolve()),
        "rows": len(texts),
        "model_name": model_name,
        "dimensions": dimensions,
        "linearization": (
            "Table Caption: {caption} | Table Headers: {headers}"
            if name == "table_schema"
            else "question"
        ),
        "text_sha256": text_hash,
    }

    final_path = output_dir / f"{name}_embeddings.npy"
    metadata_path = output_dir / f"{name}_embeddings.json"
    existing = validate_final(final_path, metadata_path, expected)
    if existing is not None:
        print(f"[{name}] reusing complete output: {final_path}", flush=True)
        return existing

    partial_path = output_dir / f"{name}_embeddings.partial.npy"
    progress_path = output_dir / f"{name}_progress.json"
    completed = 0
    actual_api_tokens = 0
    api_calls = 0
    elapsed_before = 0.0

    if partial_path.exists() or progress_path.exists():
        if not partial_path.exists() or not progress_path.exists():
            raise RuntimeError(f"Incomplete partial output for {name}")
        progress = json.loads(progress_path.read_text(encoding="utf-8"))
        for key, value in expected.items():
            if progress.get(key) != value:
                raise ValueError(
                    f"Partial {name} metadata differs at {key}: "
                    f"{progress.get(key)!r} != {value!r}"
                )
        completed = int(progress["completed_rows"])
        actual_api_tokens = int(progress.get("actual_api_tokens", 0))
        api_calls = int(progress.get("api_calls", 0))
        elapsed_before = float(progress.get("elapsed_sec", 0.0))
        embeddings = np.lib.format.open_memmap(partial_path, mode="r+")
        if embeddings.shape != (len(texts), dimensions):
            raise ValueError(f"Partial {name} embedding shape is invalid")
    else:
        embeddings = np.lib.format.open_memmap(
            partial_path,
            mode="w+",
            dtype=np.float32,
            shape=(len(texts), dimensions),
        )

    started = time.monotonic()
    starts = range(completed, len(texts), batch_size)
    for start in tqdm(
        starts,
        total=(len(texts) - completed + batch_size - 1) // batch_size,
        desc=f"OpenAI embeddings: {name}",
    ):
        end = min(start + batch_size, len(texts))
        response = client.embeddings.create(
            model=model_name,
            input=texts[start:end],
            encoding_format="float",
            dimensions=dimensions,
        )
        if len(response.data) != end - start:
            raise RuntimeError(
                f"{name} batch {start}:{end} returned {len(response.data)} rows"
            )
        ordered = sorted(response.data, key=lambda item: item.index)
        batch = l2_normalize(
            np.asarray([item.embedding for item in ordered], dtype=np.float32)
        )
        if batch.shape != (end - start, dimensions):
            raise ValueError(
                f"{name} batch shape {batch.shape} != {(end - start, dimensions)}"
            )
        embeddings[start:end] = batch
        embeddings.flush()
        completed = end
        api_calls += 1
        usage = getattr(response, "usage", None)
        if usage is not None:
            actual_api_tokens += int(getattr(usage, "total_tokens", 0) or 0)
        elapsed = elapsed_before + time.monotonic() - started
        write_json(
            progress_path,
            {
                **expected,
                "completed_rows": completed,
                "actual_api_tokens": actual_api_tokens,
                "api_calls": api_calls,
                "elapsed_sec": elapsed,
            },
        )

    elapsed = elapsed_before + time.monotonic() - started
    del embeddings
    partial_path.replace(final_path)
    final = np.load(final_path, mmap_mode="r")
    if final.shape != (len(texts), dimensions) or not np.isfinite(final).all():
        raise ValueError(f"Final validation failed for {final_path}")
    norms = np.linalg.norm(np.asarray(final), axis=1)
    metadata = {
        **expected,
        "dtype": str(final.dtype),
        "estimated_tokens": int(sum(counts)),
        "actual_api_tokens": actual_api_tokens,
        "api_calls": api_calls,
        "batch_size": batch_size,
        "elapsed_sec": elapsed,
        "estimated_cost_usd": (
            actual_api_tokens * price_per_million_tokens / 1_000_000
        ),
        "token_count": {
            "mean": float(np.mean(counts)),
            "median": float(np.median(counts)),
            "max": int(max(counts, default=0)),
        },
        "norm": {
            "min": float(norms.min()),
            "mean": float(norms.mean()),
            "max": float(norms.max()),
        },
        "embedding_path": str(final_path.resolve()),
    }
    write_json(metadata_path, metadata)
    progress_path.unlink(missing_ok=True)
    return metadata


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Create OpenAI embeddings for the controlled table-encoder comparison."
    )
    parser.add_argument("--tables-jsonl", type=Path, default=DEFAULT_TABLES)
    parser.add_argument(
        "--table-questions-jsonl", type=Path, default=DEFAULT_TABLE_QUESTIONS
    )
    parser.add_argument(
        "--text-questions-jsonl", type=Path, default=DEFAULT_TEXT_QUESTIONS
    )
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--model-name", default="text-embedding-3-large")
    parser.add_argument("--dimensions", type=int, default=3072)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--base-url", default="https://api.openai.com/v1")
    parser.add_argument("--max-retries", type=int, default=5)
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--price-per-million-tokens", type=float, default=0.13)
    return parser


def main() -> int:
    args = build_arg_parser().parse_args()
    if args.batch_size < 1:
        raise ValueError("batch-size must be positive")
    if args.dimensions < 1:
        raise ValueError("dimensions must be positive")

    api_key = os.getenv("OPENAI_API_KEY") or os.getenv("LLM_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY or LLM_API_KEY is required")

    tables = load_jsonl(args.tables_jsonl)
    table_questions = load_jsonl(args.table_questions_jsonl)
    text_questions = load_jsonl(args.text_questions_jsonl)
    if len(tables) != 6000:
        raise ValueError(f"Expected 6000 merged tables, found {len(tables)}")
    table_ids = [int(row["table_idx"]) for row in tables]
    if len(set(table_ids)) != len(table_ids):
        raise ValueError("table_idx values are not unique")
    if any(not str(row.get("question", "")).strip() for row in table_questions):
        raise ValueError("TableQA contains an empty question")
    if any(not str(row.get("question", "")).strip() for row in text_questions):
        raise ValueError("TextQA contains an empty question")

    args.output_dir.mkdir(parents=True, exist_ok=True)
    np.save(args.output_dir / "table_idxs.npy", np.asarray(table_ids, dtype=np.int64))
    np.save(
        args.output_dir / "tableqa_gold_table_idxs.npy",
        np.asarray([int(row["table_idx"]) for row in table_questions], dtype=np.int64),
    )
    np.save(
        args.output_dir / "textqa_question_indices.npy",
        np.asarray(
            [int(row.get("question_index", index)) for index, row in enumerate(text_questions)],
            dtype=np.int64,
        ),
    )

    client = OpenAI(
        api_key=api_key,
        base_url=args.base_url,
        max_retries=args.max_retries,
        timeout=args.timeout,
    )
    datasets = [
        (
            "table_schema",
            [table_schema(row) for row in tables],
            args.tables_jsonl,
        ),
        (
            "tableqa_query",
            [str(row["question"]).strip() for row in table_questions],
            args.table_questions_jsonl,
        ),
        (
            "textqa_query",
            [str(row["question"]).strip() for row in text_questions],
            args.text_questions_jsonl,
        ),
    ]

    started = time.monotonic()
    metadata = []
    for name, texts, source in datasets:
        metadata.append(
            encode_dataset(
                client=client,
                output_dir=args.output_dir,
                name=name,
                texts=texts,
                source=source,
                model_name=args.model_name,
                dimensions=args.dimensions,
                batch_size=args.batch_size,
                price_per_million_tokens=args.price_per_million_tokens,
            )
        )

    summary = {
        "stage": "OpenAI table-encoder comparison embeddings",
        "model_name": args.model_name,
        "dimensions": args.dimensions,
        "tables": len(tables),
        "table_questions": len(table_questions),
        "text_questions": len(text_questions),
        "linearization": "Table Caption: {caption} | Table Headers: {headers}",
        "l2_normalized": True,
        "datasets": metadata,
        "total_api_tokens": int(sum(row["actual_api_tokens"] for row in metadata)),
        "total_api_calls": int(sum(row["api_calls"] for row in metadata)),
        "total_estimated_cost_usd": float(
            sum(row["estimated_cost_usd"] for row in metadata)
        ),
        "wall_time_sec": time.monotonic() - started,
    }
    write_json(args.output_dir / "embedding_summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
