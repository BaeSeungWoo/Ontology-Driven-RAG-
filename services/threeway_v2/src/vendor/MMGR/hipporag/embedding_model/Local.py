"""로컬 임베딩 모델 (기본 BAAI/bge-m3, in-process).

`OpenAIEmbeddingModel` 을 그대로 상속하고 **클라이언트만 바꾼다**. 배치·정규화·
재시도 로직(`encode` / `batch_encode`)은 손대지 않는다 — 그쪽이 검증된 코드다.
원본이 쓰는 표면은 `client.embeddings.create(input=…, model=…).data[i].embedding`
하나뿐이라 오리타입으로 충분하다.
"""
from typing import Optional

from .OpenAI import OpenAIEmbeddingModel
from ..utils.config_utils import BaseConfig
from ..utils.logging_utils import get_logger

logger = get_logger(__name__)


class LocalEmbeddingModel(OpenAIEmbeddingModel):

    def __init__(self, global_config: Optional[BaseConfig] = None,
                 embedding_model_name: Optional[str] = None) -> None:
        # 부모의 __init__ 은 OpenAI(base_url=…) 를 만든다. 키가 없으면 거기서 죽으므로
        # 조부모까지 직접 올라가 구성한 뒤 로컬 클라이언트를 끼운다.
        super(OpenAIEmbeddingModel, self).__init__(global_config=global_config)
        if embedding_model_name is not None:
            self.embedding_model_name = embedding_model_name
        self._init_embedding_config()

        from graphrag3way import settings
        from graphrag3way.backend import LocalEmbeddingClient   # repo root is on sys.path

        self.client = LocalEmbeddingClient()
        self._kind = "document"
        logger.info(f"LocalEmbeddingModel: {self.embedding_model_name} <- {settings.EMBED_SOURCE}")

    def encode(self, texts):
        import numpy as np
        texts = [t.replace("\n", " ") if t != "" else " " for t in texts]
        r = self.client.embeddings.create(input=texts, model=self.embedding_model_name, kind=self._kind)
        return np.array([v.embedding for v in r.data])

    def batch_encode(self, texts, **kwargs):
        # HippoRAG passes `instruction=` only when it embeds a query (query_to_fact / query_to_passage).
        self._kind = "query" if "instruction" in kwargs else "document"
        try:
            return super().batch_encode(texts, **kwargs)
        finally:
            self._kind = "document"
