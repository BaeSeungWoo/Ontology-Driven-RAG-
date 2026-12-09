from .base import EmbeddingConfig, BaseEmbeddingModel

from ..utils.logging_utils import get_logger

logger = get_logger(__name__)


def _get_embedding_model_class(embedding_model_name: str = "text-embedding-3-large"):
    # ⚠ 로컬 분기를 **먼저** 본다. 로컬 라벨(`text-embedding-bge-m3`)은 디스패치를
    #   통과시키려고 `text-embedding` 을 일부러 남겨 두기 때문에, 순서를 바꾸면
    #   OpenAI 클래스로 새어 들어가 api.openai.com 을 때린다.
    if "bge" in embedding_model_name or embedding_model_name.startswith("local-"):
        from .Local import LocalEmbeddingModel
        return LocalEmbeddingModel
    if "text-embedding" in embedding_model_name:
        from .OpenAI import OpenAIEmbeddingModel
        return OpenAIEmbeddingModel
    elif "cohere" in embedding_model_name:
        try:
            from .Cohere import CohereEmbeddingModel
        except Exception as exc:
            raise ImportError(
                "CohereEmbeddingModel requires optional dependencies (e.g., boto3)."
            ) from exc
        return CohereEmbeddingModel
    raise ValueError(f"Unsupported embedding model: {embedding_model_name}")
