from ..utils.logging_utils import get_logger
from ..utils.config_utils import BaseConfig

from .openai_gpt import CacheOpenAI
from .base import BaseLLM

try:
    from .bedrock_llm import BedrockLLM
except Exception:
    BedrockLLM = None


logger = get_logger(__name__)


def _get_llm_class(config: BaseConfig):
    if config.llm_name.startswith('bedrock'):
        if BedrockLLM is None:
            raise ImportError(
                "BedrockLLM requires optional dependency `litellm`. "
                "Install it (e.g., `pip install litellm`) or use a non-bedrock llm_name."
            )
        return BedrockLLM(config)
    
    return CacheOpenAI.from_experiment_config(config)
    
