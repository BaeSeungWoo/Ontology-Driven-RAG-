"""Command line: `python -m graphrag3way {convert-paddle,index,reembed,pages,query,eval}`."""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from . import settings

ANSWER_MODES = ("text", "table", "integrated", "fusion", "fusion_draft")


def _multimodal(a, questions: list[str], gpu=None):
    """Build the [C] branch if page embeddings are given; precompute query embeddings first."""
    if not a.mm_emb:
        return None
    from .multimodal import MultimodalBranch
    manifest = json.loads((a.index_dir / "manifest.json").read_text())
    from . import settings
    branch = MultimodalBranch(a.index_dir / manifest["text_corpus"], a.mm_emb,
                              a.mm_emb.with_suffix(".meta.parquet"), a.mm_query_cache,
                              a.index_dir / manifest["tables"] if settings.C_TABLES else None,
                              query_encoder=gpu)
    if gpu is not None:
        return branch
    t = time.perf_counter()
    n = branch.precompute(questions)
    if n:
        print(f"[mm] encoded {n} queries in {time.perf_counter() - t:.1f} s (incl. ColQwen2 load)", flush=True)
    return branch


def _generator(a, questions: list[str], gpu=None):
    from .backend import Chat
    from .generate import Generator
    from .search import SearchService
    chat = Chat()
    return Generator(SearchService(a.index_dir, gpu=gpu), chat, _multimodal(a, questions, gpu),
                     scorer=gpu.rerank if gpu is not None else None), chat


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="graphrag3way")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("index", help="build text + table + integrated graph index")
    p.add_argument("--struct-dir", type=Path, required=True, help="structured OCR JSONL per document")
    p.add_argument("--docling-dir", type=Path, required=True, help="DoclingDocument JSON per document")
    p.add_argument("--markdown-dir", type=Path, required=True, help="<doc>/tables/<n>.md table renders")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--corpus-name", required=True)
    p.add_argument("--caption-workers", type=int, default=8)
    p.add_argument("--openie-workers", type=int, default=8)

    p = sub.add_parser("convert-paddle", help="PaddleOCR page results -> struct / extract / asset inputs of `index`")
    p.add_argument("--ocr-dir", type=Path, required=True, help="directory with *_<page>_res.json files")
    p.add_argument("--out", type=Path, required=True, help="writes <out>/{struct,extract,asset}")
    p.add_argument("--doc-name", required=True)
    p.add_argument("--bom-rows", action="store_true",
                   help="parts book: also index parts-list rows as text (tables with Parent + Part No. columns)")

    p.add_argument("--record-tables", action="store_true",
                   help="alarm lists: a header + one-row table titles the text under it (one chunk per entry)")

    p = sub.add_parser("reembed", help="rebuild embeddings + graphs of an index with the current "
                                       "embedder / thresholds (reuses OpenIE and table captions)")
    p.add_argument("--src", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)

    p = sub.add_parser("pages", help="ColQwen2 page embeddings for the [C] branch")
    p.add_argument("--pdf", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True, help="e.g. cache/pages.pt (+ pages.meta.parquet)")
    p.add_argument("--doc-name", default="")

    for name in ("query", "eval"):
        p = sub.add_parser(name)
        p.add_argument("--index-dir", type=Path, required=True)
        p.add_argument("--top-k", type=int, default=5)
        p.add_argument("--seed-type", choices=("text", "table"), default="text",
                       help="start vector for integrated mode")
        p.add_argument("--mm-emb", type=Path, help="page embeddings (.pt) — enables the [C] branch")
        p.add_argument("--mm-query-cache", type=Path, help="query embedding cache (.npz)")
    q = sub.choices["query"]
    q.add_argument("--question", required=True)
    q.add_argument("--mode", default=settings.MODE,
                   help=f"{' | '.join(ANSWER_MODES)} | fusion:<labels> (e.g. fusion:AB) | fusion_draft:VMI | "
                        f"fusion:<V/M/I labels>; default GRAPHRAG_MODE ({settings.MODE})")
    q.add_argument("--search-only", action="store_true", help="print retrieved items, no generation")
    e = sub.choices["eval"]
    e.add_argument("--qa", type=Path, required=True, help='JSON list of {"id","question","answer"}')
    e.add_argument("--modes", default=settings.MODE, help="comma separated")
    e.add_argument("--n", type=int, default=0, help="first N questions (0 = all)")
    e.add_argument("--out", type=Path, required=True)
    e.add_argument("--resume", action="store_true")
    e.add_argument("--keep-sources", action="store_true",
                   help="store what each branch retrieved (chunk / table / page ids) per question")
    return ap


def main() -> None:
    a = parser().parse_args()

    if a.cmd == "index":
        from .index import build_index
        result = build_index(a.struct_dir, a.docling_dir, a.markdown_dir, a.out, a.corpus_name,
                             a.caption_workers, a.openie_workers)
    elif a.cmd == "convert-paddle":
        from .paddle import convert
        result = convert(a.ocr_dir, a.out, a.doc_name, a.bom_rows, a.record_tables)
    elif a.cmd == "reembed":
        from .index import reembed
        result = reembed(a.src, a.out)
    elif a.cmd == "pages":
        from .multimodal import build_page_index
        result = {"pages": build_page_index(a.pdf, a.out, a.doc_name)}
    elif a.cmd == "query" and a.search_only:
        from .search import SearchService
        if a.mode not in ("text", "table", "integrated"):
            ap.error("--search-only needs a retrieval mode: text, table or integrated")
        seed = a.seed_type if a.mode == "integrated" else ("table" if a.mode == "table" else None)
        result = SearchService(a.index_dir).search(a.question, a.mode, a.top_k, seed)
    elif a.cmd == "query":
        from . import timing
        gen, _ = _generator(a, [a.question])
        timing.take()
        result = gen.answer(a.question, a.mode, a.top_k, a.seed_type if a.mode == "integrated" else None)
        result["timing"] = timing.take()
    else:
        from .evaluate import evaluate
        qs = json.loads(a.qa.read_text())[: a.n or None]
        gen, chat = _generator(a, [q["question"] for q in qs])
        result = evaluate(gen, chat, qs, [m.strip() for m in a.modes.split(",")], a.top_k,
                          a.out, a.resume, a.seed_type, a.keep_sources)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
