"""Offline query encoders for the M005 BGE-M3 / ColQwen2 index."""

import gc
import os
from functools import cached_property

import numpy as np


BGE = ("BAAI/bge-m3", "5617a9f61b028005a4858fdac845db406aefb181")
RERANKER = ("BAAI/bge-reranker-v2-m3", "953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e")
PAGE_BASE = ("vidore/colqwen2-base", "9fe8a713422a7cb4ef79ca77a09b381ee2243101")
PAGE = ("vidore/colqwen2-v1.0", "2b6ac8fb37f46a49e4841e599583d00ae8a20117")
MODEL_IGNORE_PATTERNS = ["onnx/*", "imgs/*", "*.jpg", "*.pt"]


class Models:
    """Owned by one serialized search worker and shared across equipment."""

    def __init__(self):
        self.cache = os.getenv("THREEWAY_MODEL_CACHE") or None
        self.preferred_device = os.getenv("THREEWAY_DEVICE", "cuda")
        if self.preferred_device not in {"auto", "cuda", "cpu"}:
            raise ValueError("THREEWAY_DEVICE must be auto, cuda or cpu")

    @cached_property
    def device(self):
        import torch

        if self.preferred_device == "auto":
            return "cuda" if torch.cuda.is_available() else "cpu"
        if self.preferred_device == "cuda" and not torch.cuda.is_available():
            raise RuntimeError("CUDA is unavailable on the 3way worker")
        return self.preferred_device

    @property
    def metadata(self):
        return {
            "device": self.__dict__.get("device", self.preferred_device),
            "embedding_model": BGE[0], "embedding_revision": BGE[1], "embedding_dim": 1024,
            "reranker": RERANKER[0], "reranker_revision": RERANKER[1],
            "page_model": PAGE[0], "page_revision": PAGE[1], "page_dim": 128,
            "loaded": {k: k in self.__dict__ for k in ("text_encoder", "cross_encoder", "page_encoder")},
        }

    def _snapshot(self, model):
        from huggingface_hub import snapshot_download

        return snapshot_download(model[0], revision=model[1], cache_dir=self.cache,
                                 local_files_only=True, ignore_patterns=MODEL_IGNORE_PATTERNS)

    @cached_property
    def text_encoder(self):
        import torch
        from transformers import AutoModel, AutoTokenizer

        path = self._snapshot(BGE)
        model = AutoModel.from_pretrained(path, device_map=self.device, dtype=torch.float32,
                                          local_files_only=True)
        return model.eval(), AutoTokenizer.from_pretrained(path, local_files_only=True)

    def embed(self, question):
        import torch

        model, tokenizer = self.text_encoder
        inputs = tokenizer(question, return_tensors="pt", truncation=True, max_length=8192).to(self.device)
        with torch.inference_mode():
            cls = model(**inputs).last_hidden_state[0, 0].float().cpu().numpy()
        norm = np.linalg.norm(cls)
        if cls.shape != (1024,) or not np.isfinite(norm) or norm <= 0:
            raise ValueError("Invalid BGE-M3 dense query embedding")
        return cls / norm

    @cached_property
    def cross_encoder(self):
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        path = self._snapshot(RERANKER)
        dtype = torch.float16 if self.device == "cuda" else torch.float32
        model = AutoModelForSequenceClassification.from_pretrained(
            path, device_map=self.device, dtype=dtype, local_files_only=True)
        return model.eval(), AutoTokenizer.from_pretrained(path, local_files_only=True)

    def rerank(self, question, texts):
        if not texts:
            return []
        import torch

        model, tokenizer = self.cross_encoder
        scores = []
        batch_size = 8
        with torch.inference_mode():
            while len(scores) < len(texts):
                batch = texts[len(scores):len(scores) + batch_size]
                # Start each retry with no reference to the previous batch's device tensors.
                try:
                    inputs = tokenizer([question] * len(batch), list(batch), padding=True,
                                       truncation=True, max_length=512, return_tensors="pt").to(self.device)
                    values = model(**inputs).logits.reshape(-1).float().cpu().numpy()
                except torch.cuda.OutOfMemoryError:
                    if batch_size == 1:
                        raise
                    batch_size = max(1, batch_size // 2)
                    continue
                finally:
                    inputs = None
                if len(values) != len(batch) or not np.isfinite(values).all():
                    raise ValueError("Invalid reranker scores")
                scores.extend(values.tolist())
        return scores

    @cached_property
    def page_encoder(self):
        import torch
        from colpali_engine.models import ColQwen2, ColQwen2Processor

        base, adapter = self._snapshot(PAGE_BASE), self._snapshot(PAGE)
        model, issues = ColQwen2.from_pretrained(
            base, device_map=self.device, dtype=torch.bfloat16, local_files_only=True, output_loading_info=True)
        if any(issues.values()):
            raise RuntimeError("Incomplete ColQwen2 base weights")
        report = model.load_adapter(adapter, adapter_kwargs={"local_files_only": True})
        if any(report.to_dict().values()) or report.conversion_errors:
            raise RuntimeError("Incomplete ColQwen2 adapter weights")
        return model.eval(), ColQwen2Processor.from_pretrained(adapter, config=model.config, local_files_only=True)

    def page_query(self, question):
        import torch

        model, processor = self.page_encoder
        with torch.inference_mode():
            inputs = processor.process_queries([question]).to(self.device)
            # The index producer rounded both query and page vectors to FP16 before scoring.
            vectors = model(**inputs)[0].detach().to(torch.float16).cpu().float().numpy()
        if vectors.ndim != 2 or vectors.shape[1] != 128 or not len(vectors) or not np.isfinite(vectors).all():
            raise ValueError("Invalid ColQwen2 query embeddings")
        return vectors

    def warmup(self):
        self.embed("매뉴얼")
        self.rerank("매뉴얼", ["장비 매뉴얼"])
        self.page_query("매뉴얼")

    def close(self):
        for attribute in ("text_encoder", "cross_encoder", "page_encoder"):
            self.__dict__.pop(attribute, None)
        gc.collect()
        if self.__dict__.get("device") == "cuda":
            import torch
            torch.cuda.empty_cache()
