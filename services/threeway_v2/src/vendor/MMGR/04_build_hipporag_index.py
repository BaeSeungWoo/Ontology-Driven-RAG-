#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any


MAIN_DIR = Path(__file__).resolve().parent
DEFAULT_CORPUS_JSON = MAIN_DIR / "outputs/corpus/corpus_chunks.json"
DEFAULT_BASE_DIR = MAIN_DIR / "outputs/hipporag2_workspace"

CORPUS_NAME = "corpus"
MODEL_NAME = "gpt-4o-mini"
EMBED_MODEL = "text-embedding-3-large"
BASE_URL = "https://api.openai.com/v1"


def ensure_hipporag_import_path() -> None:
    if (MAIN_DIR / "hipporag").exists():
        if str(MAIN_DIR) not in sys.path:
            sys.path.insert(0, str(MAIN_DIR))
        return

    raise RuntimeError(f"HippoRAG package not found: {MAIN_DIR / 'hipporag'}")


def load_chunks(path: Path) -> list[dict[str, Any]]:
    with path.open("r", encoding="utf-8") as f:
        payload = json.load(f)
    if not isinstance(payload, list):
        raise ValueError(f"{path} must contain a JSON array.")
    rows = [row for row in payload if isinstance(row, dict) and str(row.get("text", "")).strip()]
    if not rows:
        raise ValueError(f"{path} contains no non-empty chunk rows.")
    return rows


def format_docs(chunks: list[dict[str, Any]], include_title: bool) -> list[str]:
    docs: list[str] = []
    for idx, row in enumerate(chunks):
        text = str(row.get("text", "")).strip()
        title = str(row.get("title", "")).strip()
        if include_title and title:
            content = f"{title}\n{text}"
        else:
            content = text
        if content.strip():
            docs.append(f"{idx}:{content.strip()}")
    return docs


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Build a HippoRAG2 index from corpus chunks.")
    parser.add_argument("--corpus-json", type=Path, default=DEFAULT_CORPUS_JSON)
    parser.add_argument("--base-dir", type=Path, default=DEFAULT_BASE_DIR)
    parser.add_argument("--corpus-name", default=CORPUS_NAME)
    parser.add_argument("--model-name", default=MODEL_NAME)
    parser.add_argument("--embed-model", default=EMBED_MODEL)
    parser.add_argument("--base-url", default=BASE_URL)
    parser.add_argument("--embedding-batch-size", type=int, default=64)
    parser.add_argument("--include-title", action=argparse.BooleanOptionalAction, default=False)
    parser.add_argument("--reuse-index", action="store_true")
    parser.add_argument("--reuse-openie", action="store_true")
    return parser


def main() -> int:
    args = build_arg_parser().parse_args()
    api_key = os.getenv("OPENAI_API_KEY") or os.getenv("LLM_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY or LLM_API_KEY is required.")
    os.environ["OPENAI_API_KEY"] = api_key
    os.environ["LLM_API_KEY"] = api_key

    ensure_hipporag_import_path()
    if os.environ.get("HIPPORAG_LOG_STEPS"):   # graphrag3way.index times the indexing steps from these log lines
        import logging
        step_log = logging.getLogger("hipporag")
        step_log.setLevel(logging.INFO)
        step_log.addHandler(logging.StreamHandler(sys.stdout))
    from hipporag.HippoRAG import HippoRAG
    from hipporag.utils.config_utils import BaseConfig

    chunks = load_chunks(args.corpus_json)
    docs = format_docs(chunks, include_title=args.include_title)
    save_dir = args.base_dir / args.corpus_name
    save_dir.mkdir(parents=True, exist_ok=True)

    config = BaseConfig(
        save_dir=str(save_dir),
        llm_base_url=args.base_url,
        llm_name=args.model_name,
        embedding_model_name=args.embed_model,
        force_index_from_scratch=not args.reuse_index,
        force_openie_from_scratch=not args.reuse_openie,
        retrieval_top_k=5,
        linking_top_k=5,
        max_qa_steps=3,
        qa_top_k=5,
        graph_type="facts_and_sim_passage_node_unidirectional",
        # cosine threshold for synonym edges; depends on the embedder's similarity scale
        synonymy_edge_sim_threshold=float(os.environ.get("HIPPORAG_SYNONYMY_SIM_THRESHOLD", "0.8")),
        # KNN candidates per entity; HippoRAG keeps at most ~101 synonyms, so a smaller k gives the same edges
        # with far less memory (2047 x 68k entities OOMs a 32 GB container)
        synonymy_edge_topk=int(os.environ.get("HIPPORAG_SYNONYMY_EDGE_TOPK", "2047")),
        embedding_batch_size=args.embedding_batch_size,
        max_new_tokens=None,
        corpus_len=len(docs),
        openie_mode="online",
    )
    config.llm_mode = "openai"

    hipporag = HippoRAG(global_config=config)
    hipporag.index(docs)

    print(
        json.dumps(
            {
                "corpus_json": str(args.corpus_json),
                "base_dir": str(args.base_dir),
                "corpus_name": args.corpus_name,
                "chunks": len(docs),
                "working_dir": str(hipporag.working_dir),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
