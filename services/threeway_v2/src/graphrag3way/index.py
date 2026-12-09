"""Build an index: HippoRAG 2 text graph + table schemas + integrated graph + manifest.

Layout of <out>/:
  text/                        MMGR pipeline (struct JSON -> chunks -> OpenIE -> HippoRAG 2)
  tables/final/final_tables.jsonl
  graph/                       hipporag_adjacency.npz, table_table.npz, passage_table.npz, ids
  manifest.json
"""
from __future__ import annotations

import json
import os
import pickle
import re
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import sparse

from . import settings, timing
from .backend import embedding_client
from .graph import threshold_similarity, unit
from .io import load_jsonl, load_script, write_json
from .tables import prepare_tables


# Output lines of the MMGR pipeline that start an indexing step (stage 04 logs come from HippoRAG.index).
STEP_MARKS = (("[stage01]", "text.01_struct"), ("[stage02]", "text.02_text_only"), ("[stage03]", "text.03_chunk"),
              ("[stage04]", "text.04_load"),
              ("Performing OpenIE", "text.openie"),                  # passage embedding + OpenIE (LLM, 2 calls/chunk)
              ("Encoding Entities", "text.embed_entities"), ("Encoding Facts", "text.embed_facts"),
              ("Constructing Graph", "text.graph_edges"),
              ("Expanding graph with synonymy edges", "text.synonym_edges"),
              ("Graph construction completed", "text.save"))
PROGRESS = re.compile(r"\d+%\|")                                  # tqdm bars: not echoed


def _run_timed(cmd: list[str], env: dict) -> None:
    """Run `cmd`, echo its output, and add the time between the STEP_MARKS lines to `timing`."""
    proc = subprocess.Popen(cmd, env={**env, "PYTHONUNBUFFERED": "1", "HIPPORAG_LOG_STEPS": "1"},
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    cur, t = None, time.perf_counter()

    def close(now):
        if cur:
            timing.add(cur, now - t)

    for line in proc.stdout:
        if not PROGRESS.search(line):
            sys.stdout.write(line)
        name = next((n for m, n in STEP_MARKS if m in line), None)
        if name:
            now = time.perf_counter()
            close(now)
            cur, t = name, now
    rc = proc.wait()
    close(time.perf_counter())
    if rc:
        raise subprocess.CalledProcessError(rc, cmd)


def build_text_index(struct_dir: Path | None, run_dir: Path, corpus: str, openie_workers: int,
                     reuse: bool = False) -> Path:
    """Run MMGR stages 01-04 (stages 05-09 are question generation/eval and are not shipped).

    reuse=True: chunks and OpenIE results already exist in run_dir; only stage 04 runs and
    only embeddings + graph are rebuilt (no LLM call).
    """
    env = {**os.environ,
           "PYTHON": sys.executable, "CORPUS_NAME": corpus, "RUN_NAME": corpus,
           "INPUT_DIR": str(struct_dir or run_dir), "RUN_DIR": str(run_dir),
           **{f"RUN_STAGE0{i}": "0" for i in range(5, 10)},
           **({"RUN_STAGE01": "0", "RUN_STAGE02": "0", "RUN_STAGE03": "0", "STAGE04_REUSE_OPENIE": "1"}
              if reuse else {}),
           "STAGE04_OPENIE_MAX_WORKERS": str(openie_workers),   # default 480 would flood one llama.cpp
           "HIPPORAG_SYNONYMY_SIM_THRESHOLD": str(settings.SYNONYM_SIM),
           "MODEL_NAME": settings.LLM_MODEL, "EMBED_MODEL": settings.EMBED_MODEL,
           "BASE_URL": settings.LLM_BASE_URL,
           "PYTHONPATH": os.pathsep.join([str(settings.REPO), os.environ.get("PYTHONPATH", "")])}
    env.setdefault("OPENAI_API_KEY", "local")
    env.setdefault("LLM_API_KEY", env["OPENAI_API_KEY"])
    _run_timed(["bash", str(settings.VENDOR / "MMGR" / "run_pipeline.sh")], env)
    model_dir = run_dir / "hipporag2_workspace" / corpus / settings.hippo_model_dirname()
    if not (model_dir / "graph.pickle").is_file():
        raise FileNotFoundError(f"HippoRAG index missing: {model_dir}")
    return model_dir


def build_graph(hippo_dir: Path, tables_path: Path, graph_dir: Path) -> dict:
    graph_dir.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(settings.VENDOR / "IntegratedKG"))
    emb = load_script("ikg_32", settings.VENDOR / "IntegratedKG" / "32_prepare_openai_table_embeddings.py")
    tables = load_jsonl(tables_path)
    if not tables:
        raise ValueError("no tables after preprocessing")
    with timing.stage("graph.table_embed"):
        emb.encode_dataset(embedding_client(), graph_dir, "table_schema",
                           [emb.table_schema(t) for t in tables], tables_path,
                           settings.EMBED_MODEL, settings.EMBED_DIM, 128, 0.0)
    t_edges = time.perf_counter()
    schemas = unit(np.load(graph_dir / "table_schema_embeddings.npy"))
    table_idxs = np.asarray([int(t["table_idx"]) for t in tables], dtype=np.int64)
    if len(set(table_idxs.tolist())) != len(table_idxs):
        raise ValueError("duplicate table_idx")

    with (hippo_dir / "graph.pickle").open("rb") as f:
        g = pickle.load(f)
    entities = pd.read_parquet(hippo_dir / "entity_embeddings/vdb_entity.parquet", columns=["hash_id"])
    passages = pd.read_parquet(hippo_dir / "chunk_embeddings/vdb_chunk.parquet", columns=["hash_id", "embedding"])
    node = {str(v["name"]): i for i, v in enumerate(g.vs)}
    entity_idx = np.asarray([node[str(k)] for k in entities["hash_id"]], dtype=np.int64)
    passage_idx = np.asarray([node[str(k)] for k in passages["hash_id"]], dtype=np.int64)

    # HippoRAG edges as a symmetric matrix, with room for the table nodes after them.
    n = g.vcount() + len(tables)
    e = np.asarray(g.get_edgelist(), dtype=np.int64).reshape(-1, 2)
    w = np.asarray(g.es["weight"], dtype=np.float32)
    off = e[:, 0] != e[:, 1]
    adj = sparse.coo_matrix((np.concatenate([w, w[off]]),
                             (np.concatenate([e[:, 0], e[off, 1]]), np.concatenate([e[:, 1], e[off, 0]]))),
                            shape=(n, n), dtype=np.float32).tocsr()
    adj.sum_duplicates()
    sparse.save_npz(graph_dir / "hipporag_adjacency.npz", adj)
    np.save(graph_dir / "entity_node_indices.npy", entity_idx)
    np.save(graph_dir / "passage_node_indices.npy", passage_idx)
    np.save(graph_dir / "table_idxs.npy", table_idxs)

    r = settings.RETRIEVAL
    tt = threshold_similarity(schemas, schemas, r.tau_tt, symmetric=True)
    pvec = unit(np.vstack(passages["embedding"].to_numpy()))
    if pvec.shape[1] != schemas.shape[1]:
        raise ValueError("passage and table embeddings differ in dimension")
    pt = threshold_similarity(pvec, schemas, r.tau_pt, symmetric=False)
    sparse.save_npz(graph_dir / "table_table.npz", tt)
    sparse.save_npz(graph_dir / "passage_table.npz", pt)
    timing.add("graph.edges", time.perf_counter() - t_edges)
    return {"entities": len(entity_idx), "passages": len(passage_idx), "n_tables": len(tables),
            "table_table_edges": tt.nnz // 2, "passage_table_edges": pt.nnz}


def _manifest(out: Path, corpus: str, hippo_dir: Path, tables: Path, summary: dict) -> dict:
    manifest = {
        "version": 1, "corpus_name": corpus,
        "text_corpus": str((out / "text/corpus/corpus_chunks.json").relative_to(out)),
        "hipporag_save_dir": str(hippo_dir.parent.relative_to(out)),
        "hipporag_model_dir": str(hippo_dir.relative_to(out)),
        "graph": "graph", "tables": str(tables.relative_to(out)),
        "embedding_model": settings.EMBED_MODEL, "llm_model": settings.LLM_MODEL,
        "embedding_dim": settings.EMBED_DIM, "embedding_source": settings.EMBED_SOURCE,
        "embedding_query_prefix": settings.EMBED_QUERY_PREFIX,
        "embedding_doc_prefix": settings.EMBED_DOC_PREFIX, "retrieval": settings.retrieval_dict(),
        "synonym_sim": settings.SYNONYM_SIM, **summary,
    }
    write_json(out / "manifest.json", manifest)
    write_json(out / "timing.json", {**timing.take(), "passages": summary.get("passages"),
                                     "n_tables": summary.get("n_tables")})
    return manifest


def reembed(src: Path, out: Path) -> dict:
    """New index from an existing one with another embedder / other thresholds (current settings).

    Reuses what the LLM produced (chunks, OpenIE triples, table captions); rebuilds embeddings,
    the HippoRAG graph and the table graph. GRAPHRAG_LLM_MODEL must be the model that built `src`.
    """
    import shutil
    src, out = src.resolve(), out.resolve()
    old = json.loads((src / "manifest.json").read_text())
    if old["llm_model"] != settings.LLM_MODEL:
        raise ValueError(f"src was built with LLM {old['llm_model']!r}; set GRAPHRAG_LLM_MODEL to it")
    if (out / "manifest.json").exists():
        raise FileExistsError(f"index already built: {out}")
    corpus, ws = old["corpus_name"], Path(old["hipporag_save_dir"])
    (out / ws).mkdir(parents=True, exist_ok=True)
    for name in ("struct_json", "text_only", "corpus"):
        shutil.copytree(src / "text" / name, out / "text" / name, dirs_exist_ok=True)
    for f in (src / ws).glob("openie_results_*.json"):
        shutil.copy2(f, out / ws / f.name)
    shutil.copytree(src / "tables", out / "tables", dirs_exist_ok=True)
    timing.take()
    hippo_dir = build_text_index(None, out / "text", corpus, 1, reuse=True)
    tables = out / old["tables"]
    return _manifest(out, corpus, hippo_dir, tables, build_graph(hippo_dir, tables, out / "graph"))


def build_index(struct_dir: Path, docling_dir: Path, markdown_dir: Path, out: Path,
                corpus: str, caption_workers: int = 8, openie_workers: int = 8) -> dict:
    for p in (struct_dir, docling_dir, markdown_dir):
        if not p.is_dir():
            raise FileNotFoundError(p)
    if not list(struct_dir.glob("*.jsonl")) or not list(docling_dir.glob("*.json")):
        raise ValueError("struct JSONL and Docling JSON inputs are required")
    out = out.resolve()
    if (out / "manifest.json").exists():
        raise FileExistsError(f"index already built: {out}")
    out.mkdir(parents=True, exist_ok=True)
    timing.take()
    hippo_dir = build_text_index(struct_dir.resolve(), out / "text", corpus, openie_workers)
    tables = prepare_tables(docling_dir.resolve(), markdown_dir.resolve(), struct_dir.resolve(),
                            out / "tables", workers=caption_workers)
    return _manifest(out, corpus, hippo_dir, tables, build_graph(hippo_dir, tables, out / "graph"))
