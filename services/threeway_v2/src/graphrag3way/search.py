"""Retrieval over a built index: `text` (HippoRAG 2), `table`, `integrated` (passages + tables)."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from scipy import sparse

from . import settings, timing
from .backend import embedding_client
from .graph import minmax, ppr, transition_matrix, unit
from .io import load_jsonl, load_script

MODES = ("text", "table", "integrated")
FactSources = dict[tuple[str, str, str], set[str]]


def _fact_sources(hippo, facts) -> FactSources:
    """Look up the indexed passages that supplied each selected relation."""
    sources = {}
    for fact in facts:
        triple = tuple(fact)
        if chunk_ids := hippo.proc_triples_to_docs.get(str(triple)):
            sources[triple] = chunk_ids
    return sources


class SearchService:
    def __init__(self, index_dir: Path, gpu=None):
        self.index_dir = Path(index_dir).resolve()
        self.manifest = json.loads((self.index_dir / "manifest.json").read_text(encoding="utf-8"))
        self.damping_integrated = float(self.manifest["retrieval"]["damping"])
        for key, attr in (("embedding_model", "EMBED_MODEL"), ("embedding_source", "EMBED_SOURCE"),
                          ("embedding_dim", "EMBED_DIM"), ("embedding_query_prefix", "EMBED_QUERY_PREFIX"),
                          ("embedding_doc_prefix", "EMBED_DOC_PREFIX")):
            if key in self.manifest:           # the index decides how queries are embedded
                setattr(settings, attr, self.manifest[key])
        g = self.graph_dir = self.index_dir / self.manifest["graph"]
        self.tables = load_jsonl(self.index_dir / self.manifest["tables"])
        if [int(t["table_idx"]) for t in self.tables] != np.load(g / "table_idxs.npy").tolist():
            raise ValueError("table rows and graph table ids differ")
        self.table_emb = np.load(g / "table_schema_embeddings.npy")
        self.entity_idx = np.load(g / "entity_node_indices.npy")
        self.passage_idx = np.load(g / "passage_node_indices.npy")
        self.n_nodes = sparse.load_npz(g / "hipporag_adjacency.npz").shape[0]
        self.table_offset = self.n_nodes - len(self.tables)
        self.passages = pd.read_parquet(
            self.index_dir / self.manifest["hipporag_model_dir"] / "chunk_embeddings/vdb_chunk.parquet",
            columns=["hash_id", "content"])
        if len(self.passages) != len(self.passage_idx):
            raise ValueError("passage rows and graph indices differ")
        self.gpu = gpu
        self.embedder = embedding_client(self.manifest["embedding_model"]) if gpu is None else None
        self._hippo = None
        self._transition: dict[bool, tuple] = {}
        self._seeds: dict[str, tuple[np.ndarray, FactSources]] = {}
        self.passage_scope = self.table_scope = None  # Boolean row masks for the active manual scope.

    #region HippoRAG
    def hippo(self):
        if self._hippo is None:
            for p in (settings.VENDOR / "MMGR", settings.VENDOR / "IntegratedKG", settings.REPO):
                if str(p) not in sys.path:
                    sys.path.insert(0, str(p))
            from hipporag.HippoRAG import HippoRAG
            from hipporag.utils.config_utils import BaseConfig
            cfg = BaseConfig(
                save_dir=str(self.index_dir / self.manifest["hipporag_save_dir"]),
                llm_base_url=settings.LLM_BASE_URL, llm_name=self.manifest["llm_model"],
                embedding_model_name=self.manifest["embedding_model"],
                force_index_from_scratch=False, force_openie_from_scratch=False,
                retrieval_top_k=50, linking_top_k=5, max_qa_steps=3, qa_top_k=5,
                graph_type="facts_and_sim_passage_node_unidirectional", embedding_batch_size=64,
                max_new_tokens=None, corpus_len=len(self.passages), openie_mode="online",
                damping=settings.DAMP_TEXT)
            cfg.llm_mode = "openai"
            os.environ.setdefault("OPENAI_API_KEY", "local")
            with timing.stage("load.hippo"):
                h = HippoRAG(global_config=cfg)
                h.prepare_retrieval_objects()
            if h.passage_node_idxs != self.passage_idx.tolist() or \
                    h.entity_node_idxs != self.entity_idx.tolist():
                raise ValueError("HippoRAG node order differs from the integrated graph")
            self._hippo = h
        return self._hippo
    #endregion

    def prepare_integrated(self) -> None:
        self.hippo()
        self._transition_for(True)

    def _transition_for(self, integrated: bool) -> tuple:
        if integrated not in self._transition:
            with timing.stage("load.transition"):
                self._transition[integrated] = transition_matrix(self.graph_dir, integrated)
        return self._transition[integrated]

    # ------------------------------------------------------------------ seeds
    def _query_vec(self, question: str) -> np.ndarray:
        if self.gpu is not None:
            return unit(self.gpu.encode(question)[0])
        kind = {"kind": "query"} if hasattr(self.embedder, "encode") else {}   # local client only
        r = self.embedder.embeddings.create(model=self.manifest["embedding_model"], input=[question],
                                         dimensions=self.manifest["embedding_dim"], **kind)
        return unit(r.data[0].embedding)

    def _prepare_query(self, h, question):
        if self.gpu is None:
            h.get_query_embeddings([question])
            return
        # This index uses the same BGE query for fact and passage retrieval. HippoRAG
        # reads these two mappings before considering its own embedding model.
        vector = self._query_vec(question)
        h.query_to_embedding = {"triple": {question: vector}, "passage": {question: vector}}

    def table_seed(self, question: str) -> np.ndarray:
        sim = np.maximum(self.table_emb @ self._query_vec(question), 0.0)
        if float(sim.sum()) <= 0:
            raise ValueError("no positive query-table similarity")
        seed = np.zeros(self.n_nodes, dtype=np.float32)
        seed[self.table_offset:] = sim / sim.sum()
        return seed

    def text_seed(self, question: str, *, fact_sources: FactSources | None = None) -> np.ndarray:
        """HippoRAG 2 start vector: fact-linked entities + passages x passage_weight (memoized per question)."""
        if question not in self._seeds:
            self._seeds = {question: self._text_seed(question)}  # keep only the latest question
        seed, sources = self._seeds[question]
        if fact_sources is not None:
            fact_sources.update(sources)
        return seed

    def _text_seed(self, question: str) -> tuple[np.ndarray, FactSources]:
        h = self.hippo()
        self._prepare_query(h, question)
        top_ids, facts, _ = h.rerank_facts(question, h.get_fact_scores(question))
        fact_scores = minmax(np.asarray(h.fact_embeddings) @ h.query_to_embedding["triple"][question])
        seed = np.zeros(self.n_nodes, dtype=np.float32)
        seed[self.passage_idx] = settings.PASSAGE_WEIGHT * minmax(
            np.asarray(h.passage_embeddings) @ h.query_to_embedding["passage"][question])
        if facts:
            entity_seed = load_script("ikg_seed", settings.VENDOR / "IntegratedKG" /
                                      "25_prepare_hipporag_text_seeds.py").entity_seed
            to_entity = {int(node): i for i, node in enumerate(self.entity_idx)}
            pos, vals = entity_seed(h, facts, fact_scores[np.asarray(top_ids, dtype=np.int64)], to_entity)
            for p, v in zip(pos, vals):
                seed[self.entity_idx[p]] = v
        if float(seed.sum()) <= 0:
            raise ValueError("no positive HippoRAG seed score")
        return seed / seed.sum(), _fact_sources(h, facts)

    #region Search-I
    def search(self, question: str, mode: str, top_k: int = 10,
               seed_type: str | None = None, *, fact_sources: FactSources | None = None) -> list[dict[str, Any]]:
        # 질문이 비어있거나, 요청한 검색 개수가 1개 미만인지 체크
        if not question.strip() or top_k < 1:
            raise ValueError("empty question or non-positive top_k")

        # BRANCHES["A"]
        if mode == "text":
            return self._search_text(question, top_k, fact_sources=fact_sources)
        
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")

        # branches["B"] -- mode == table | seed_type == table  // integrated 모드는 CLI를 통한 테스트모드이므로 실제는 branches[B]만 해당됨
        integrated = mode == "integrated"   # false
        if integrated and seed_type not in ("text", "table"):
            raise ValueError("integrated mode needs seed_type=text or table")
        
        br = "I" if integrated else "B" # br = "B"
        with timing.stage(f"{br}.seed"):
            # 질문 벡터와 각 표의 벡터를 비교해 질문과 비슷한 표에 더 큰 시작 점수를 줌
            seed = self.text_seed(question, fact_sources=fact_sources) if seed_type == "text" else self.table_seed(question)

        # 처음 표 검색시에는 self._transition[False]에 그래프 전이 행렬을 저장
        transition = self._transition_for(integrated)

        # 표 검색용 DAMP_TABLE 옵션을 선택. PPR에서 그래프 연결을 따라 점수를 전파하는 정도에 영향을 줌
        damping = self.damping_integrated if integrated else settings.DAMP_TABLE

        with timing.stage(f"{br}.ppr"):
            # ppr 실행. 그래프의 연결관계를 반영해 노드별 최종 점수를 계산
            scores = ppr(*transition, seed, damping)
        
        tables = scores[self.table_offset:] # 전체 노드 점수에서 표 노드의 점수만 꺼냄. tables에는 점수만 담겨있음
        cand = np.concatenate([scores[self.passage_idx], tables]) if integrated else tables # cand = tables
        n_pass = len(self.passages) if integrated else 0    # n_pass = 0 / 문단에 해당하는 구간의 길이가 0 이라는 의미
        order = np.argsort(-cand, kind="stable")    # 표의 인덱스를 점수가 높은 순서로 정렬

        # 허용된 표의 인덱스만 남김
        if self.table_scope is not None:
            scope = np.concatenate((self.passage_scope, self.table_scope)) if integrated else self.table_scope
            order = order[scope[order]]

        # 표 내용과 메타데이터가 담긴 결과를 반환
        return [self._passage(int(r), float(cand[r])) if r < n_pass
                else self._table(int(r) - n_pass, float(cand[r]))
                for r in order[:top_k]]
    #endregion

    def dense(self, question: str, top_k: int) -> list[dict[str, Any]]:
        """[V] vanilla RAG: bge-m3 cosine over the text chunks (HippoRAG's passage vectors), no graph, no LLM."""
        h = self.hippo()
        with timing.stage("V.embed"):
            self._prepare_query(h, question)
        with timing.stage("V.dense"):
            pos, sc = h.dense_passage_retrieval(question)
        return self._ranked_passages(pos, sc, top_k)

    def integrated_split(self, question: str, kp: int, kt: int, seed_type: str = "text", *,
                         fact_sources: FactSources | None = None) -> tuple[list[dict], list[dict]]:
        """One integrated-graph PPR (passages + tables), returned as (top kp passages, top kt tables)."""
        with timing.stage("I.seed"):
            seed = self.text_seed(question, fact_sources=fact_sources) if seed_type == "text" else self.table_seed(question)
        transition = self._transition_for(True)
        with timing.stage("I.ppr"):
            scores = ppr(*transition, seed, self.damping_integrated)
        ps, ts = scores[self.passage_idx], scores[self.table_offset:]
        passages, tables = np.argsort(-ps, kind="stable"), np.argsort(-ts, kind="stable")
        if self.passage_scope is not None:
            passages = passages[self.passage_scope[passages]]
            tables = tables[self.table_scope[tables]]
        return ([self._passage(int(r), float(ps[r])) for r in passages[:kp]],
                [self._table(int(r), float(ts[r])) for r in tables[:kt]])

    # 질문과 벡터 유사도가 높은 사실을 최대 5개 찾고, 그중 답을 찾는데 도움이 되는 사실을 LLM으로 골라 그래프 검색에 넘겨줌.
    # '사실'은 매뉴얼에서 미리 추출해 인덱스에 저장한 (주어,관계,목적어) 형태의 정보
    def _search_text(self, question: str, top_k: int, *, fact_sources: FactSources | None = None) -> list[dict[str, Any]]:

        h = self.hippo()    # HippoRAG 객체를 로드 / linking_top_k = 5, 후보를 5개로 제한
        h.global_config.damping = settings.DAMP_TEXT    # 그래프에서 점수를 전파하는 알고리즘 PPR의 damping 설정을 지정        
        h.global_config.passage_node_weight = settings.PASSAGE_WEIGHT   # PPR의 시작 점수에 문단 벡터 유사도를 얼마나 반영할지 PASSAGE_WEIGHT를 설정

        with timing.stage("A.embed"):
            self._prepare_query(h, question)    # 질문을 임베딩 벡터로 준비
        with timing.stage("A.fact_score"):
            fact_scores = h.get_fact_scores(question)   # 질문 벡터와 인덱스에 저장된 각 사실 벡터의 내적을 계산하고 점수를 정규화
        with timing.stage("A.fact_filter"):                 
            # ids : 선택된 사실이 fact_scores에서 차지하는 배열 위치
            # facts : 선택된 사실 내용
            # linking_top_k = 5에 따라 상위 사실을 최대 5개 고름. rerank_facts 내부의 rerank_filter()가 질문과 후보 5개를 받고, LLM이 질문에 도움이 된다고 판단한 사실만 남겨냄
            ids, facts, _ = h.rerank_facts(question, fact_scores)
        with timing.stage("A.ppr"):
            # 선택된 사실이 있으면
            if facts:
                # pos : 검색된 문단의 위치 / sc : 문단별 점수
                # facts로 그래프의 시작점이 될 엔티티를 찾고, ids로 각 사실의 기존 유사도 점수를 꺼냄
                pos, sc = h.graph_search_with_fact_entities( # 실제 그래프 탐색
                    query=question, link_top_k=5, query_fact_scores=fact_scores, top_k_facts=facts,
                    top_k_fact_indices=ids, passage_node_weight=settings.PASSAGE_WEIGHT)
                
                if fact_sources is not None:
                    fact_sources.update(_fact_sources(h, facts))
            else:
                # 질문벡터와 문단벡터를 직접 비교
                pos, sc = h.dense_passage_retrieval(question)

        # 상위 top_k개를 type, id, score, contet가 담긴 문단 목록으로 반환
        return self._ranked_passages(pos, sc, top_k)

    def _ranked_passages(self, pos, scores, top_k):
        # 검색 범위 제한 확인 - worker.py에서 set_scope를 통해 service.passage_scope = None 이므로 if문은 생략
        # 실제 사용은 특정 PDF 문서만 검색 대상으로 지정한 경우에 사용
        if self.passage_scope is not None:
            keep = self.passage_scope[pos]
            pos, scores = np.asarray(pos)[keep], np.asarray(scores)[keep]

        # 최종 후보 20개에 대한 문단 정보를 반환
        return [
            self._passage(int(p), float(s)) 
            for p, s in zip(pos[:top_k], scores[:top_k])
        ]

    def _passage(self, pos: int, score: float) -> dict[str, Any]:
        # 벡터 문단 위치를 이용해서 원본 데이터를 가져옴
        row = self.passages.iloc[pos]

        return {
            "type": "passage",              # 검색 결과 종류    →   문단과 표 구분
            "id": str(row["hash_id"]),      # 문단 고유 ID      →   중복 제거 및 관계 연결 
            "score": score,                 # 검색 점수         →   검색 순위 및 재정렬
            "content": str(row["content"])  # 실제 문단 본문    →   LLM 근거 및 PDF 출처 연결
        }

    def _table(self, pos: int, score: float) -> dict[str, Any]:
        t = self.tables[pos]
        return {"type": "table", "id": int(t["table_idx"]), "score": score,
                "caption": t["caption"], "table": t["table"], "source": t["metadata"]}
