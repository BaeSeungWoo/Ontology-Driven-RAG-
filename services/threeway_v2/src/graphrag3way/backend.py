"""LLM chat client and an in-process embedding client that mimics `OpenAI().embeddings`.

Two consumers read the embedding response: HippoRAG uses `.data[i].embedding`, and
IntegratedKG/32 re-sorts by `.data[i].index` (OpenAI batches are unordered). Both are provided.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from . import settings, timing
from .gpu import GPUInferenceError


class OutputLimit(GPUInferenceError):
    pass


def check_finish(reason):
    if reason == "length":
        raise OutputLimit("모델 길이 제한으로 답변이 잘렸습니다. 질문 범위를 좁혀 주세요.")
    if reason != "stop":
        raise GPUInferenceError(f"모델이 답변을 끝내지 못했습니다 ({reason}).")


def chat_extra(repetition_penalty=None) -> dict:
    # Gemma-4 under llama.cpp --jinja thinks by default and returns an empty `content`.
    if settings.is_openai():
        return {}
    extra = {"chat_template_kwargs": {"enable_thinking": False}}
    if repetition_penalty is not None:
        extra["repetition_penalty"] = repetition_penalty
    return extra


def openai_client():
    from openai import OpenAI
    key = os.getenv("OPENAI_API_KEY") or os.getenv("LLM_API_KEY") or "local"  # local server ignores it
    return OpenAI(base_url=settings.LLM_BASE_URL, api_key=key)


class Chat:
    def __init__(self, model: str | None = None):
        self.client = openai_client()
        self.model = model or settings.LLM_MODEL

    def token_count(self, system, user):
        url = str(self.client.base_url).rstrip("/").removesuffix("/v1") + "/tokenize"
        result = self.client.post(url, cast_to=dict[str, object], body={
            "model": self.model, "add_generation_prompt": True, **chat_extra(),
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        })
        return result["count"], result["max_model_len"]

    def __call__(self, system: str, user: str, max_tokens: int | None = None, *, repetition_penalty=None) -> str:
        limit = max_tokens or settings.ANSWER_TOKENS
        kwargs = {"max_tokens": limit} if limit else {}
        r = self.client.chat.completions.create(
            model=self.model, temperature=0, extra_body=chat_extra(repetition_penalty),
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            **kwargs)
        timing.llm(getattr(r, "usage", None))
        if max_tokens is None:  # Search rewrites have their own short output cap.
            check_finish(r.choices[0].finish_reason)
        return r.choices[0].message.content or ""

    def stream(self, system: str, user: str, *, repetition_penalty=None):
        with self.client.chat.completions.create(
            model=self.model, temperature=0, extra_body=chat_extra(repetition_penalty), stream=True,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            **({"max_tokens": settings.ANSWER_TOKENS} if settings.ANSWER_TOKENS else {}),
        ) as response:
            reason = None
            for chunk in response:
                if chunk.choices:
                    choice = chunk.choices[0]
                    reason = choice.finish_reason or reason
                    if choice.delta.content:
                        yield choice.delta.content
            check_finish(reason)


@dataclass
class _Vec:
    embedding: list
    index: int = 0


@dataclass
class _Resp:
    data: list


class LocalEmbeddingClient:
    """SentenceTransformer model (default bge-m3), loaded once per process.

    `kind` selects the prefix: "query" for search queries, "document" for everything stored in the index.
    """
    _model = None

    def __init__(self):
        self.embeddings = self   # so that `client.embeddings.create(...)` works

    def create(self, input, model=None, dimensions=None, kind="document", **_):   # `dimensions` is OpenAI-only
        texts = [input] if isinstance(input, str) else list(input)
        return _Resp([_Vec(v, i) for i, v in enumerate(self.encode(texts, kind))])

    def encode(self, texts: list[str], kind: str = "document") -> list[list[float]]:
        if LocalEmbeddingClient._model is None:
            import json
            import torch
            from sentence_transformers import SentenceTransformer
            device = settings.EMBED_DEVICE or ("cuda" if torch.cuda.is_available() else "cpu")
            kwargs = json.loads(settings.EMBED_ST_KWARGS) if settings.EMBED_ST_KWARGS else {}
            if settings.EMBED_DTYPE:
                kwargs.setdefault("model_kwargs", {})["torch_dtype"] = getattr(torch, settings.EMBED_DTYPE)
            LocalEmbeddingClient._model = SentenceTransformer(settings.EMBED_SOURCE, device=device, **kwargs)
        prefix = settings.EMBED_QUERY_PREFIX if kind == "query" else settings.EMBED_DOC_PREFIX
        arr = LocalEmbeddingClient._model.encode(
            [prefix + t for t in texts] if prefix else texts, batch_size=settings.EMBED_BATCH,
            convert_to_numpy=True, normalize_embeddings=True, show_progress_bar=False)
        if arr.shape[1] != settings.EMBED_DIM:
            raise ValueError(f"GRAPHRAG_EMBED_DIM={settings.EMBED_DIM} but "
                             f"{settings.EMBED_SOURCE} returned {arr.shape[1]} dims")
        return arr.tolist()


def embedding_client(model: str | None = None):
    """Same dispatch rule as vendor HippoRAG: 'bge' or 'local-' in the name -> in-process, else OpenAI API."""
    m = model or settings.EMBED_MODEL
    if "bge" in m or m.startswith("local-"):
        return LocalEmbeddingClient()
    from openai import OpenAI
    return OpenAI(base_url=settings.EMBED_BASE_URL, api_key=os.getenv("OPENAI_API_KEY"))


class Scorer:
    """Relevance of chunk texts to a question: cross-encoder if settings.RERANKER, else embedder cosine."""
    _ce = None

    def __init__(self, embedder):
        self.embedder, self._doc = embedder, {}

    def __call__(self, question: str, texts: list[str]) -> list[float]:
        if settings.RERANKER:
            import torch
            if Scorer._ce is None:
                from sentence_transformers import CrossEncoder
                device = settings.EMBED_DEVICE or ("cuda" if torch.cuda.is_available() else "cpu")
                half = {"model_kwargs": {"torch_dtype": torch.float16}} if device.startswith("cuda") else {}
                Scorer._ce = CrossEncoder(settings.RERANKER, device=device, max_length=512, **half)
            pairs = [(question, t) for t in texts]
            for bs in (32, 8):
                try:
                    return [float(x) for x in Scorer._ce.predict(pairs, batch_size=bs, show_progress_bar=False)]
                except torch.cuda.OutOfMemoryError:     # the LLM server shares the GPU: on 2026-10-28 the [C]/[M]
                    torch.cuda.empty_cache()            # rerank of big parts-book pools died on 73 of 180 questions
            return [float(x) for x in Scorer._ce.predict(pairs, batch_size=1, show_progress_bar=False)]
        import numpy as np
        local = hasattr(self.embedder, "encode")
        new = [t for t in texts if t not in self._doc]
        if new:
            r = self.embedder.embeddings.create(input=new, model=settings.EMBED_MODEL, **({} if not local else {"kind": "document"}))
            self._doc.update({t: np.asarray(v.embedding, dtype=np.float32) for t, v in zip(new, r.data)})
        q = self.embedder.embeddings.create(input=[question], model=settings.EMBED_MODEL,
                                            **({} if not local else {"kind": "query"})).data[0].embedding
        q = np.asarray(q, dtype=np.float32)
        return [float(self._doc[t] @ q / (np.linalg.norm(self._doc[t]) * np.linalg.norm(q))) for t in texts]
