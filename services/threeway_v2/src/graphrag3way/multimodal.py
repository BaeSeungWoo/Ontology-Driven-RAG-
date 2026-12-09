"""[C] branch: ColQwen2 page retrieval -> manual text on the retrieved pages.

The generator is text-only, so a retrieved page contributes the text chunk that covers it,
not the image. Page embeddings are computed once (`encode-pages`); query embeddings can be
precomputed and cached so that ColQwen2 (~6 GB) does not have to share the GPU with the LLM.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

import numpy as np

from . import timing


def qkey(question: str) -> str:
    return hashlib.sha256(question.strip().encode()).hexdigest()[:24]


def page_in_range(page: int, pages: Any) -> bool:
    """`pages` is {'start':5,'end':7,'range':'5-7'} or a string like '5-7' / '5'."""
    if isinstance(pages, dict):
        try:
            return int(pages["start"]) <= page <= int(pages["end"])
        except Exception:
            pages = pages.get("range", "")
    m = re.match(r"\s*(\d+)\s*-\s*(\d+)", str(pages))
    if m:
        return int(m.group(1)) <= page <= int(m.group(2))
    m = re.match(r"\s*(\d+)", str(pages))
    return bool(m) and int(m.group(1)) == page


def page_span(pages: Any) -> tuple[int, int]:
    """First and last page of a chunk's `pages` field ((0, -1) when unknown)."""
    if isinstance(pages, dict):
        try:
            return int(pages["start"]), int(pages["end"])
        except Exception:
            pages = pages.get("range", "")
    a = re.findall(r"\d+", str(pages))
    return (int(a[0]), int(a[-1])) if a else (0, -1)


def maxsim(q, pages) -> list[float]:
    """ColBERT late interaction: sum over query tokens of the max over page patches."""
    q = q.float()
    if q.dim() == 3:
        q = q[0]
    return [float((q @ p.to("cpu").float().T).max(dim=1).values.sum()) for p in pages]


class ColQwen2:
    def __init__(self, name: str = "vidore/colqwen2-v1.0", device: str | None = None):
        import torch
        from colpali_engine.models import ColQwen2 as Model, ColQwen2Processor
        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        self.model = Model.from_pretrained(name, torch_dtype=torch.bfloat16,
                                           device_map=self.device).eval()
        # The adapter holds the tokenizer; its model config comes from the base checkpoint.
        self.processor = ColQwen2Processor.from_pretrained(name, config=self.model.config)

    def encode_query(self, text: str):
        import torch
        with torch.inference_mode():
            x = self.processor.process_queries([text]).to(self.device)
            return self.model(**x)[0].detach().to(torch.float16).cpu()

    def encode_images(self, paths: list[Path], batch: int = 2) -> list:
        import torch
        from PIL import Image
        out = []
        with torch.inference_mode():
            for i in range(0, len(paths), batch):
                imgs = [Image.open(p).convert("RGB") for p in paths[i:i + batch]]
                emb = self.model(**self.processor.process_images(imgs).to(self.device))
                out += [e.detach().to(torch.float16).cpu() for e in emb]
        return out

    def unload(self):
        import torch
        del self.model, self.processor
        if torch.cuda.is_available():
            torch.cuda.empty_cache()


def build_page_index(pdf: Path, out_emb: Path, doc_name: str = "", dpi: int = 100) -> int:
    """Render every PDF page and store ColQwen2 patch embeddings (+ `<out_emb>.meta.parquet`)."""
    import pandas as pd
    import pypdfium2 as pdfium
    import torch
    img_dir = out_emb.parent / f"{out_emb.stem}_pages"
    img_dir.mkdir(parents=True, exist_ok=True)
    doc, paths = pdfium.PdfDocument(str(pdf)), []
    for i in range(len(doc)):
        p = img_dir / f"page_{i + 1:04d}.png"
        doc[i].render(scale=dpi / 72).to_pil().save(p)
        paths.append(p)
    doc.close()
    enc = ColQwen2()
    embs = enc.encode_images(paths)
    enc.unload()
    torch.save(embs, out_emb)
    pd.DataFrame([{"asset_path": str(p), "doc_name": doc_name,
                   "related_section": f"{doc_name} > page {i + 1}", "page_range": str(i + 1),
                   "n_patches": int(e.shape[0])} for i, (p, e) in enumerate(zip(paths, embs))]
                 ).to_parquet(out_emb.with_suffix(".meta.parquet"), index=False)
    return len(embs)


def table_chunks(tables_jsonl: Path) -> list[dict]:
    """Index tables as page-addressable chunks, so that a page holding only a table still yields evidence."""
    out = []
    for line in Path(tables_jsonl).read_text(encoding="utf-8").splitlines():
        t = json.loads(line)
        m, tb = t["metadata"], t["table"]
        pages = (m.get("merge") or {}).get("source_pages") or [m["page_no"]]
        body = "\n".join(" | ".join(str(c) for c in row) for row in [tb["header"], *tb["rows"]])
        out.append({"text": f"Table: {t.get('caption', '')}\n{body}", "pages": f"{min(pages)}-{max(pages)}",
                    "table_idx": t["table_idx"]})
    return out


class MultimodalBranch:
    def __init__(self, corpus_json: Path, page_emb: Path, page_meta: Path,
                 query_cache: Path | None = None, tables_jsonl: Path | None = None, query_encoder=None):
        import pandas as pd
        import torch
        self.chunks = json.loads(Path(corpus_json).read_text())
        if tables_jsonl:                 # after the text chunks: "first chunk per page" still prefers text
            self.chunks += table_chunks(tables_jsonl)
        self.meta = pd.read_parquet(page_meta).to_dict("records")
        self.page_scope = None  # Matching row positions in the page embedding store.
        self.pages = torch.load(page_emb, map_location="cpu", weights_only=False)
        if len(self.pages) != len(self.meta):
            raise ValueError(f"{len(self.pages)} page embeddings vs {len(self.meta)} meta rows")
        self.cache_path = Path(query_cache) if query_cache else None
        self.cache: dict[str, np.ndarray] = {}
        if self.cache_path and self.cache_path.exists():
            with np.load(self.cache_path) as z:
                self.cache = {k: z[k] for k in z.files}
        self._encoder = query_encoder

    def precompute(self, questions: list[str]) -> int:
        """Encode uncached questions, save the cache, unload the encoder. Returns #encoded."""
        todo = [q for q in dict.fromkeys(questions) if qkey(q) not in self.cache]
        if not todo:
            return 0
        enc = ColQwen2()
        for q in todo:
            self.cache[qkey(q)] = enc.encode_query(q).float().numpy()
        enc.unload()
        if self.cache_path:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            np.savez_compressed(self.cache_path, **self.cache)
        return len(todo)

    def _top_pages(self, question: str, top_k: int) -> list[tuple[int, float, dict]]:
        import torch
        k = qkey(question)
        if k in self.cache:
            q = torch.from_numpy(self.cache[k])
        else:
            with timing.stage("C.encode"):
                self._encoder = self._encoder or ColQwen2()
                q = self._encoder.encode_query(question)
        with timing.stage("C.maxsim"):
            positions = range(len(self.pages)) if self.page_scope is None else self.page_scope
            scores = maxsim(q, (self.pages[i] for i in positions))
        order = np.argsort(-np.asarray(scores, dtype=np.float32))[:top_k]
        return [(int(str(self.meta[positions[i]]["page_range"]).split("-")[0]),
                 float(scores[i]), self.meta[positions[i]]) for i in order]

    def search(self, question: str, top_k: int = 3, exclude: set[str] | None = None,
               score=None, exclude_tables: set | None = None, near: list[int] = ()) -> list[dict[str, Any]]:
        """Top-k pages -> text.

        Without `score`: the first chunk covering each page. With `score(question, texts) -> scores`:
        every chunk on those pages except `exclude` (chunk texts another branch already returned)
        and `exclude_tables` (table ids), re-scored, best `top_k` handed over. `near` = chunk indices
        (another branch's hits) whose pages join the retrieved pages, so that a table printed next to
        a retrieved passage can be handed over.
        """

        # _top_pages()가 질문과 페이지 이미지의 유사도를 계산해 상위 페이지를 가져옴  (페이지 번호, 이미지 유사도 점수, 페이지 메타데이터)
        pages = self._top_pages(question, top_k)

        # 점수 함수가 있고, near가 있는 경우 페이지를 보강
        if score is not None and near:
            # 이미 찾은 페이지 번호는 seen에 적재
            seen = {p for p, _, _ in pages}
            # near로 보강할 페이지를 seen에 추가
            for i in near:
                a, b = page_span(self.chunks[i].get("pages"))
                for p in range(a, b + 1):
                    if p not in seen:
                        seen.add(p)
                        pages.append((p, 0.0, {}))

        def item(page, score, row, chunk):
            return {"type": "figure_page", "id": page, "score": score,
                    "content": f"(page {page}) {chunk['text']}",
                    "source": {"related_section": chunk.get("title") or row.get("related_section", ""),
                               "pages": chunk["pages"], "table_idx": chunk.get("table_idx")}}

        # 점수가 없으면 빈 결과 목록 out을 만듬 / 점수 함수를 넘기지 않은 경우에 실행됨
        if score is None:
            out = []
            # 각 페이지를 순회하며 페이지 범위가 맞는 첫 번째 청크를 찾음. 해당 청크에 텍스트가 있으면 페이지 이미지 검색 점수와 함께 담고, out을 반환
            for page, s, row in pages:
                chunk = next((c for c in self.chunks if page_in_range(page, c.get("pages"))), None)
                if chunk and chunk["text"]:
                    out.append(item(page, s, row, chunk))
            return out
        
        # 재정렬할 후보를 담을 pool을 생성. 청크 본문을 키로 사용해서 같은 본문을 한번만 담음
        pool = {}
        # 후보 페이지마다 청크를 확인. 
        for page, _, row in pages:
            for c in self.chunks:
                # 페이지에 걸쳐있고, pool이나 exclude에 같은 본문이 없고, 표 ID가 exclude_tables에 없으면 후보에 넣음
                if page_in_range(page, c.get("pages")) and c["text"] not in pool and c["text"] not in (exclude or ()) \
                        and c.get("table_idx") not in (exclude_tables or ()):
                    pool[c["text"]] = (page, row, c)

        # 모든 후보가 걸러져 pool이 빈 경우 []를 반환
        if not pool:
            return []

        # pool에서 본문만 꺼내 texts를 만들고 score(question, texts)로 질문과 각 후보의 관련성을 재채점
        texts = list(pool)
        with timing.stage("C.rerank"):
            scores = score(question, texts)

        # 점수가 높은 순서로 정렬해서 상위 top_k개의 텍스트/표 근거를 반환 → out["M"]
        return [item(pool[texts[i]][0], float(scores[i]), *pool[texts[i]][1:])
                for i in np.argsort(-np.asarray(scores, dtype=np.float32))[:top_k]]

    # self.multimodal()을 호출하면 search가 실행됨
    __call__ = search
