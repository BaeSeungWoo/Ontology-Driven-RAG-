#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

import numpy as np
from scipy import sparse
from tqdm import tqdm

from common import MAIN_DIR, REPO_DIR, load_jsonl, write_json


DEFAULT_GRAPH_DIR = MAIN_DIR / "outputs/merged_gamma_free/graph"
DEFAULT_QUESTIONS = MAIN_DIR / "outputs/merged_gamma_free/query_seeds/text/questions.jsonl"
DEFAULT_RERANK_RESULTS = (
    MAIN_DIR / "outputs/hipporag_damping_comparison/d0.15/retrieval_results.jsonl"
)
DEFAULT_HIPPORAG_SAVE_DIR = (
    REPO_DIR / "aicp_outputs/hipporag2_workspace/FanucMultiDoc"
)
DEFAULT_OUTPUT_DIR = MAIN_DIR / "outputs/seed_corrected_grid/query_seeds/text"


def load_rerank_rows(path: Path) -> dict[int, dict[str, Any]]:
    rows = {}
    for row in load_jsonl(path):
        rows[int(row["question_index"])] = row
    return rows


def prepare_hipporag(args: argparse.Namespace, corpus_len: int):
    mmgr_dir = REPO_DIR / "MMGR"
    if str(mmgr_dir) not in sys.path:
        sys.path.insert(0, str(mmgr_dir))
    from hipporag.HippoRAG import HippoRAG
    from hipporag.utils.config_utils import BaseConfig

    config = BaseConfig(
        save_dir=str(args.hipporag_save_dir),
        llm_base_url=args.base_url,
        llm_name=args.model_name,
        embedding_model_name=args.embedding_model,
        force_index_from_scratch=False,
        force_openie_from_scratch=False,
        retrieval_top_k=50,
        linking_top_k=args.linking_top_k,
        max_qa_steps=3,
        qa_top_k=5,
        graph_type="facts_and_sim_passage_node_unidirectional",
        embedding_batch_size=args.embedding_batch_size,
        max_new_tokens=None,
        corpus_len=corpus_len,
        openie_mode="online",
    )
    config.llm_mode = "openai"
    hipporag = HippoRAG(global_config=config)
    hipporag.prepare_retrieval_objects()
    return hipporag


def fact_indices(
    hipporag: Any,
    facts: list[list[str]],
    key_to_index: dict[str, int],
) -> list[int]:
    indices = []
    for fact in facts:
        text = str(tuple(fact))
        key = hipporag.fact_embedding_store.text_to_hash_id.get(text)
        if key is None or key not in key_to_index:
            raise ValueError(f"Reranked fact is missing from the fact store: {text}")
        indices.append(key_to_index[key])
    return indices


def entity_seed(
    hipporag: Any,
    facts: list[list[str]],
    selected_fact_scores: np.ndarray,
    graph_to_entity_position: dict[int, int],
) -> tuple[list[int], list[float]]:
    from hipporag.utils.misc_utils import compute_mdhash_id

    totals: dict[str, float] = {}
    counts: dict[str, int] = {}
    graph_indices: dict[str, int] = {}
    for fact, fact_score in zip(facts, selected_fact_scores.tolist()):
        for phrase in (str(fact[0]).lower(), str(fact[2]).lower()):
            phrase_key = compute_mdhash_id(phrase, prefix="entity-")
            phrase_id = hipporag.node_name_to_vertex_idx.get(phrase_key)
            if phrase_id is None or phrase_id not in graph_to_entity_position:
                continue
            weighted = float(fact_score)
            degree = len(hipporag.ent_node_to_chunk_ids.get(phrase_key, set()))
            if degree:
                weighted /= degree
            totals[phrase] = totals.get(phrase, 0.0) + weighted
            counts[phrase] = counts.get(phrase, 0) + 1
            graph_indices[phrase] = phrase_id

    averaged = [
        (phrase, totals[phrase] / counts[phrase]) for phrase in totals
    ]
    averaged.sort(key=lambda item: item[1], reverse=True)
    averaged = averaged[: hipporag.global_config.linking_top_k]
    return (
        [graph_to_entity_position[graph_indices[phrase]] for phrase, _ in averaged],
        [max(float(score), 0.0) for _, score in averaged],
    )


def minmax_columns(values: Any) -> Any:
    minimum = values.amin(dim=0, keepdim=True)
    maximum = values.amax(dim=0, keepdim=True)
    denominator = maximum - minimum
    return (values - minimum) / denominator.clamp_min(1e-12)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--graph-dir", type=Path, default=DEFAULT_GRAPH_DIR)
    parser.add_argument("--questions-jsonl", type=Path, default=DEFAULT_QUESTIONS)
    parser.add_argument("--rerank-results-jsonl", type=Path, default=DEFAULT_RERANK_RESULTS)
    parser.add_argument("--hipporag-save-dir", type=Path, default=DEFAULT_HIPPORAG_SAVE_DIR)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--model-name", default="gpt-4o-mini")
    parser.add_argument("--embedding-model", default="text-embedding-3-large")
    parser.add_argument("--base-url", default="https://api.openai.com/v1")
    parser.add_argument("--embedding-batch-size", type=int, default=64)
    parser.add_argument("--linking-top-k", type=int, default=5)
    parser.add_argument("--score-batch-size", type=int, default=32)
    parser.add_argument("--matrix-device", default="auto")
    parser.add_argument("--limit", type=int, default=None)
    return parser


def main() -> int:
    args = build_arg_parser().parse_args()
    api_key = os.getenv("OPENAI_API_KEY") or os.getenv("LLM_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY or LLM_API_KEY is required")
    os.environ["OPENAI_API_KEY"] = api_key
    os.environ["LLM_API_KEY"] = api_key

    questions = load_jsonl(args.questions_jsonl)
    if args.limit is not None:
        questions = questions[: args.limit]
    rerank_rows = load_rerank_rows(args.rerank_results_jsonl)
    if any(index not in rerank_rows for index in range(len(questions))):
        raise ValueError("Saved HippoRAG2 reranking results do not cover all questions")

    passage_node_indices = np.load(args.graph_dir / "passage_node_indices.npy")
    entity_node_indices = np.load(args.graph_dir / "entity_node_indices.npy")
    hipporag = prepare_hipporag(args, len(passage_node_indices))
    if hipporag.passage_node_idxs != passage_node_indices.tolist():
        raise ValueError("HippoRAG passage order does not align with the integrated graph")
    if hipporag.entity_node_idxs != entity_node_indices.tolist():
        raise ValueError("HippoRAG entity order does not align with the integrated graph")

    query_texts = [str(row["question"]) for row in questions]
    hipporag.get_query_embeddings(query_texts)

    import torch

    if args.matrix_device == "auto":
        matrix_device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    else:
        matrix_device = torch.device(args.matrix_device)
    if matrix_device.type == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("CUDA matrix scoring was requested but is unavailable")

    fact_matrix = torch.from_numpy(
        np.asarray(hipporag.fact_embeddings, dtype=np.float32)
    ).to(matrix_device)
    passage_matrix = torch.from_numpy(
        np.asarray(hipporag.passage_embeddings, dtype=np.float32)
    ).to(matrix_device)
    graph_to_entity_position = {
        int(graph_index): position
        for position, graph_index in enumerate(entity_node_indices.tolist())
    }
    fact_key_to_index = {
        key: index for index, key in enumerate(hipporag.fact_node_keys)
    }

    entity_rows = []
    entity_cols = []
    entity_values = []
    passage_scores = np.zeros(
        (len(questions), len(passage_node_indices)), dtype=np.float32
    )
    entity_masses = []
    passage_masses = []
    fallback_count = 0

    starts = range(0, len(questions), args.score_batch_size)
    for start in tqdm(
        starts,
        total=(len(questions) + args.score_batch_size - 1) // args.score_batch_size,
        desc="HippoRAG2 seed batches",
    ):
        end = min(start + args.score_batch_size, len(questions))
        triple_queries = torch.from_numpy(
            np.vstack(
                [hipporag.query_to_embedding["triple"][query] for query in query_texts[start:end]]
            ).astype(np.float32)
        ).to(matrix_device)
        passage_queries = torch.from_numpy(
            np.vstack(
                [hipporag.query_to_embedding["passage"][query] for query in query_texts[start:end]]
            ).astype(np.float32)
        ).to(matrix_device)
        with torch.inference_mode():
            normalized_fact_scores = minmax_columns(fact_matrix @ triple_queries.T)
            normalized_passage_scores = minmax_columns(
                passage_matrix @ passage_queries.T
            )
        normalized_fact_scores = normalized_fact_scores.cpu().numpy()
        normalized_passage_scores = normalized_passage_scores.cpu().numpy().T
        del triple_queries, passage_queries

        for local, question_index in enumerate(range(start, end)):
            rerank = rerank_rows[question_index]
            facts = rerank.get("rerank_log", {}).get("facts_after_rerank", [])
            indices = (
                fact_indices(hipporag, facts, fact_key_to_index) if facts else []
            )
            if not facts:
                fallback_count += 1
            selected_scores = (
                normalized_fact_scores[np.asarray(indices, dtype=np.int64), local]
                if indices
                else np.empty(0, dtype=np.float32)
            )
            positions, values = entity_seed(
                hipporag,
                facts,
                selected_scores,
                graph_to_entity_position,
            )
            passage_values = (
                normalized_passage_scores[local]
                * hipporag.global_config.passage_node_weight
            )
            combined_sum = float(sum(values) + passage_values.sum())
            if combined_sum <= 0:
                raise ValueError(f"No seed mass for question {question_index}")
            normalized_entity_values = [value / combined_sum for value in values]
            passage_scores[question_index] = passage_values / combined_sum
            entity_rows.extend([question_index] * len(positions))
            entity_cols.extend(positions)
            entity_values.extend(normalized_entity_values)
            entity_masses.append(float(sum(normalized_entity_values)))
            passage_masses.append(float(passage_scores[question_index].sum()))

    entity_scores = sparse.coo_matrix(
        (np.asarray(entity_values, dtype=np.float32), (entity_rows, entity_cols)),
        shape=(len(questions), len(entity_node_indices)),
        dtype=np.float32,
    ).tocsr()

    args.output_dir.mkdir(parents=True, exist_ok=True)
    sparse.save_npz(args.output_dir / "entity_scores.npz", entity_scores)
    np.save(args.output_dir / "passage_scores.npy", passage_scores)
    with (args.output_dir / "questions.jsonl").open("w", encoding="utf-8") as f:
        for row in questions:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    total_masses = np.asarray(entity_masses) + np.asarray(passage_masses)
    summary = {
        "questions": len(questions),
        "seed_policy": "HippoRAG2 entity plus dense passage",
        "linking_top_k": args.linking_top_k,
        "passage_node_weight": float(hipporag.global_config.passage_node_weight),
        "dense_fallback_queries": fallback_count,
        "mean_entity_mass": float(np.mean(entity_masses)),
        "mean_passage_mass": float(np.mean(passage_masses)),
        "min_total_mass": float(total_masses.min()),
        "max_total_mass": float(total_masses.max()),
        "all_seed_rows_sum_to_one": bool(np.allclose(total_masses, 1.0, atol=1e-5)),
        "reranking_source": str(args.rerank_results_jsonl),
        "reranking_api_calls": 0,
    }
    write_json(args.output_dir / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
