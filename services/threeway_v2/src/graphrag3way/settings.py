"""All tunables in one place. Every value can be overridden by an environment variable."""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
VENDOR = REPO / "vendor"


def _env(name: str, default):
    raw = os.getenv(name)
    return default if raw in (None, "") else type(default)(raw)


@dataclass(frozen=True)
class Retrieval:
    """Graph construction thresholds + integrated PPR damping. Recorded in the index manifest;
    queries use the manifest values. Thresholds are cosine values, so they depend on the embedder."""
    lambda_schema: float = 1.0
    tau_tt: float = _env("GRAPHRAG_TAU_TT", 0.30)     # table-table edge threshold
    tau_pt: float = _env("GRAPHRAG_TAU_PT", 0.70)     # passage-table edge threshold
    damping: float = _env("GRAPHRAG_DAMP_INT", 0.30)  # PPR damping, integrated graph


RETRIEVAL = Retrieval()
# HippoRAG synonym edges: entity pairs with cosine >= this (at most 100 per entity).
SYNONYM_SIM = _env("GRAPHRAG_SYNONYM_SIM", 0.80)


def retrieval_dict() -> dict:
    return asdict(RETRIEVAL)


# Local serving (llama.cpp OpenAI-compatible server + in-process bge-m3).
LLM_BASE_URL = _env("GRAPHRAG_LLM_BASE_URL", "http://127.0.0.1:8001/v1")
LLM_MODEL = _env("GRAPHRAG_LLM_MODEL", "gemma4")
# Label only. HippoRAG dispatches on the substring "text-embedding", so keep it in the name.
EMBED_MODEL = _env("GRAPHRAG_EMBED_MODEL", "text-embedding-bge-m3")
EMBED_SOURCE = _env("GRAPHRAG_EMBED_SOURCE", "BAAI/bge-m3")   # weights actually loaded
EMBED_DIM = _env("GRAPHRAG_EMBED_DIM", 1024)
EMBED_BATCH = _env("GRAPHRAG_EMBED_BATCH", 32)
EMBED_DEVICE = _env("GRAPHRAG_EMBED_DEVICE", "")              # "" = cuda if available
EMBED_BASE_URL = _env("GRAPHRAG_EMBED_BASE_URL", "https://api.openai.com/v1")  # API embeddings only
# Instruction-tuned local embedders (e.g. EmbeddingGemma): text prepended to queries / stored items.
EMBED_QUERY_PREFIX = _env("GRAPHRAG_EMBED_QUERY_PREFIX", "")
EMBED_DOC_PREFIX = _env("GRAPHRAG_EMBED_DOC_PREFIX", "")
EMBED_DTYPE = _env("GRAPHRAG_EMBED_DTYPE", "")                # "" | bfloat16 | float32
EMBED_ST_KWARGS = _env("GRAPHRAG_EMBED_ST_KWARGS", "")        # JSON passed to SentenceTransformer(...)

# Retrieval knobs that are not part of the manifest (swept: flat between 0.3 and 0.7).
PASSAGE_WEIGHT = _env("GRAPHRAG_PASSAGE_W", 0.05)   # HippoRAG passage_node_weight
DAMP_TEXT = _env("GRAPHRAG_DAMP_TEXT", 0.50)        # HippoRAG PPR damping
DAMP_TABLE = _env("GRAPHRAG_DAMP_TABLE", 0.15)      # table-only PPR damping

# [C] branch: which text a retrieved page hands over.
#   first  = the first chunk that covers the page (original behaviour)
#   rerank = all chunks on the retrieved pages, minus chunks [A] already returned, re-scored against the
#            question; the top-k are handed over. Scorer: RERANKER (cross-encoder) if set, else the index embedder.
C_SELECT = _env("GRAPHRAG_C_SELECT", "first")
C_TABLES = _env("GRAPHRAG_C_TABLES", 0)             # 1: [C] also hands over the tables on the retrieved pages
C_NEAR_A = _env("GRAPHRAG_C_NEAR_A", 0)             # 1: the pages of [A]'s passages join [C]'s pages (rerank only)
# [A] branch: retrieve this many passages by graph search, re-score them against the question and keep top-k.
# 0 = off (graph-search order). The gold passage is often retrieved but ranked 6-20.
A_POOL = _env("GRAPHRAG_A_POOL", 0)
RERANKER = _env("GRAPHRAG_RERANKER", "")            # e.g. BAAI/bge-reranker-v2-m3

# Generation prompts: v1 = the recorded FANUC prompts; v2 = item-focused prompts for worker questions (generate.py).
PROMPTS = _env("GRAPHRAG_PROMPTS", "v1")
# How a table reaches the prompt: list = Python lists of header and rows; records = one line per row, "column: value".
TABLE_ROWS = _env("GRAPHRAG_TABLE_ROWS", "list")

# fusion_draft: before the final answer, add up to ID_HOP passages that print the rarer part / item numbers of the
# question or draft 1 ([D]); numbers printed in more than ID_HOP_MAX_DF passages are ignored. 0 = off.
ID_HOP = _env("GRAPHRAG_ID_HOP", 0)
ID_HOP_MAX_DF = _env("GRAPHRAG_ID_HOP_MAX_DF", 30)
# fusion_draft: if the final answer gives a part / item number that no passage or table prints, write it again once.
ID_CHECK = _env("GRAPHRAG_ID_CHECK", 0)
# [B]: search table schemas with the question rewritten into the manual's terms (1 LLM call); cache file optional.
B_REWRITE = _env("GRAPHRAG_B_REWRITE", 0)
# [A] (with A_POOL): add the graph-search pool of the rewritten question, then rerank everything on the question.
A_REWRITE = _env("GRAPHRAG_A_REWRITE", 0)
REWRITE_CACHE = _env("GRAPHRAG_REWRITE_CACHE", "")

# VMI split (modes fusion:VMI, fusion_draft:VMI). [V] vanilla dense RAG: pool, cross-encoder to top-k (0 = plain dense);
# V_EXCLUDE=1 skips passages [I] already has. [I] = KG passages (A_POOL [+ A_REWRITE] [+ integrated PPR]) reranked +
# tables (I_MERGE: quota = [B] order, rrf = [B] + integrated order, order = one integrated-PPR list, union = rrf
# passages + [B] tables). M_NEAR=1: pages of [I]'s passages join [M]'s pages. VMI_WEIGHTS: prompt budget V,M,I.
# Defaults = the measured setting (2026-10-29: Claude judge 125 -> 129 correct vs A/B/C on 180 worker questions).
# Answer mode when none is given (cli query / eval, cascade manual stage). "fusion_draft" = the A/B/C split.
MODE = _env("GRAPHRAG_MODE", "fusion_draft:VMI")
V_POOL = _env("GRAPHRAG_V_POOL", 20)
V_EXCLUDE = _env("GRAPHRAG_V_EXCLUDE", 1)
I_MERGE = _env("GRAPHRAG_I_MERGE", "quota")
I_TABLES = _env("GRAPHRAG_I_TABLES", 5)
I_PPR_POOL = _env("GRAPHRAG_I_PPR_POOL", 20)
M_NEAR = _env("GRAPHRAG_M_NEAR", 1)
VMI_WEIGHTS = _env("GRAPHRAG_VMI_WEIGHTS", "1,1,2")
V_K = _env("GRAPHRAG_V_K", 0)                       # passages [V] hands over (0 = top-k)
I_K = _env("GRAPHRAG_I_K", 0)                       # passages [I] hands over (0 = top-k); tables: I_TABLES

# Appended to every generation system prompt, e.g. "Answer in Korean." (the prompts themselves are English).
ANSWER_NOTE = _env("GRAPHRAG_ANSWER_NOTE", "")

# Prompt budget in characters (fits a 16k-token llama.cpp context).
SOURCE_CHARS = _env("GRAPHRAG_SOURCE_CHARS", 24000)
ANSWER_TOKENS = _env("GRAPHRAG_ANSWER_TOKENS", 0)  # Enabled by the vLLM worker.

# Table captioning during indexing.
CAPTION_ATTEMPTS = _env("GRAPHRAG_CAPTION_ATTEMPTS", 4)
CAPTION_MAX_TABLE_TOKENS = _env("GRAPHRAG_CAPTION_MAX_TABLE_TOKENS", 11000)


def is_openai() -> bool:
    return "api.openai.com" in LLM_BASE_URL


def hippo_model_dirname() -> str:
    """Must equal HippoRAG's working_dir rule: f"{llm}_{embedding}" with '/' -> '_'."""
    return f"{LLM_MODEL.replace('/', '_')}_{EMBED_MODEL.replace('/', '_')}"
