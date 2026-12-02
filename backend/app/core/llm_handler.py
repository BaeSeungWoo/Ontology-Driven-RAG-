# backend/app/core/llm_handler.py

import os
import json
import httpx
import base64
from functools import cached_property
from pathlib import Path
from openai import AsyncOpenAI, OpenAI
from google import genai
from google.genai import types

from app.factories.config import LLMConfig

# LLM 응답 대기 상한. read 는 스트리밍에서 청크 사이 간격에 적용되므로
# 토큰이 계속 나오는 한 긴 답변도 끊기지 않는다. 반대로 서버가 응답을
# 멈추면 무한 대기 대신 예외가 발생해 사용자에게 오류를 표시할 수 있다.
LLM_TIMEOUT = httpx.Timeout(connect=10.0, read=60.0, write=10.0, pool=10.0)

class BaseLLM:
    # astream(): 토큰 단위 스트리밍, ainvoke(): 전체 답변을 문자열로 반환.

    async def astream(self, messages: list):
        raise NotImplementedError
    
    async def ainvoke(self, messages: list) -> str:
        raise NotImplementedError

    def invoke(self, messages: list) -> str:
        raise NotImplementedError

# ──────────────────────────────────────────────────────────────────────────────
#  OpenAI
# ──────────────────────────────────────────────────────────────────────────────

class OpenAILLM(BaseLLM):
    def __init__(self, cfg: LLMConfig):
        # base_url 을 주면 vLLM 같은 OpenAI 호환 서버로 그대로 붙는다.
        # 그런 서버는 키를 검사하지 않지만 SDK 가 빈 키를 거부하므로 "EMPTY" 를 쓴다.
        base_url = cfg.base_url or os.getenv("OPENAI_BASE_URL")
        api_key  = cfg.api_key or os.getenv("OPENAI_API_KEY") or ("EMPTY" if base_url else None)

        self.client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=LLM_TIMEOUT,
        )
        self.model       = cfg.model_name
        self.temperature = cfg.temperature
        self.max_tokens  = cfg.max_tokens

    @cached_property
    def _sync_client(self):
        return OpenAI(api_key=self.client.api_key, base_url=self.client.base_url, timeout=LLM_TIMEOUT)

    def invoke(self, messages: list) -> str:
        response = self._sync_client.chat.completions.create(
            model=self.model, messages=messages, stream=False,
            temperature=self.temperature, max_tokens=self.max_tokens,
        )
        return response.choices[0].message.content or ""

    async def astream(self, messages: list):
        stream = await self.client.chat.completions.create(
            model=self.model,
            messages=messages,
            stream=True,
            temperature=self.temperature,
            max_tokens=self.max_tokens,
        )
        async for chunk in stream:
            if chunk.choices[0].delta.content:
                yield chunk.choices[0].delta.content

    async def ainvoke(self, messages: list) -> str:
        response = await self.client.chat.completions.create(
            model=self.model,
            messages=messages,
            stream=False,
            temperature=self.temperature,
            max_tokens=self.max_tokens,
        )

        return response.choices[0].message.content or ""


# ──────────────────────────────────────────────────────────────────────────────
#  Ollama
# ──────────────────────────────────────────────────────────────────────────────

class OllamaLLM(BaseLLM):
    def __init__(self, cfg: LLMConfig):
        # config.base_url 우선, 없으면 환경변수 fallback
        self.base_url    = cfg.base_url or os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
        self.model       = cfg.model_name
        self.temperature = cfg.temperature
        self.num_ctx     = cfg.num_ctx
        self.max_tokens  = cfg.max_tokens

    async def astream(self, messages: list):
        prompt = self._to_prompt(messages)

        async with httpx.AsyncClient(timeout=LLM_TIMEOUT) as client:
            async with client.stream(
                "POST",
                f"{self.base_url}/api/generate",
                json={
                    "model":  self.model,
                    "prompt": prompt,
                    "stream": True,
                    "options": {
                        "temperature": self.temperature,
                        "num_ctx":     self.num_ctx,
                        "num_predict": self.max_tokens,
                    },
                    "think": False,
                },
            ) as response:
                async for line in response.aiter_lines():
                    if not line:
                        continue
                    data = json.loads(line)

                    # thinking 모델: 최종 답변은 response 키에 담김
                    # 추론 중에는 thinking 키에 담기므로 무시
                    token = (
                        # data.get("response", "")
                        data.get("response")
                        or data.get("content")
                        or data.get("message", {}).get("content", "")
                    )
                    if token:
                        yield token             

    async def ainvoke(self, messages: list) -> str:
        prompt = self._to_prompt(messages)

        async with httpx.AsyncClient(timeout=LLM_TIMEOUT) as client:
            response = await client.post(
                f"{self.base_url}/api/generate",
                json={
                    "model": self.model,
                    "prompt": prompt,
                    "stream": False,
                    "options": {
                        "temperature": self.temperature,
                        "num_ctx": self.num_ctx,
                        "num_predict": self.max_tokens,
                    },
                    "think": False,
                },
            )
            response.raise_for_status()
            data = response.json()

        return (
            data.get("response")
            or data.get("content")
            or data.get("message", {}).get("content", "")
            or ""
        )

    def invoke(self, messages: list) -> str:
        prompt = self._to_prompt(messages)

        payload = {
            "model": self.model,
            "prompt": prompt,
            "stream": False,
            "options": {
                "temperature": self.temperature,
                "num_ctx": self.num_ctx,
                "num_predict": self.max_tokens,
            },
            "think": False,
        }

        with httpx.Client(timeout=300.0) as client:
            response = client.post(
                f"{self.base_url}/api/generate",
                json=payload,
            )
            response.raise_for_status()
            data = response.json()

        return (
            data.get("response")
            or data.get("content")
            or data.get("message", {}).get("content", "")
            or ""
        )


    @staticmethod
    def _to_prompt(messages: list) -> str:
        role_map = {"system": "[SYSTEM]", "user": "[USER]", "assistant": "[ASSISTANT]"}
        prompt = ""
        for m in messages:
            tag = role_map.get(m["role"], "[USER]")
            prompt += f"{tag}\n{m['content']}\n\n"
        prompt += "[ASSISTANT]\n"
        return prompt

    @staticmethod
    def _encode_images(image_paths: list[str]) -> list[str]:
        out: list[str] = []
        project_root = Path(__file__).resolve().parents[3]

        for path_str in image_paths:
            path = Path(path_str)

            if not path.is_absolute():
                path = project_root / "pipeline" / path

            path = path.resolve()

            if not path.exists():
                raise FileNotFoundError(f"image not found: {path}")

            raw = path.read_bytes()
            out.append(base64.b64encode(raw).decode("utf-8"))

        return out

# ──────────────────────────────────────────────────────────────────────────────
#  Anthropic
# ──────────────────────────────────────────────────────────────────────────────

class AnthropicLLM(BaseLLM):
    def __init__(self, cfg: LLMConfig):
        self.api_key     = cfg.api_key or os.getenv("ANTHROPIC_API_KEY")
        self.model       = cfg.model_name
        self.temperature = cfg.temperature
        self.max_tokens  = cfg.max_tokens
        self.url         = "https://api.anthropic.com/v1/messages"

    async def astream(self, messages: list):
        # system 메시지 분리 (Anthropic API 규격)
        system_prompt = next(
            (m["content"] for m in messages if m["role"] == "system"), ""
        )
        user_messages = [
            {"role": m["role"], "content": m["content"]}
            for m in messages if m["role"] != "system"
        ]

        payload = {
            "model":       self.model,
            "max_tokens":  self.max_tokens,
            "temperature": self.temperature,
            "stream":      True,
            "messages":    user_messages,
        }
        if system_prompt:
            payload["system"] = system_prompt

        headers = {
            "x-api-key":         self.api_key,
            "anthropic-version": "2023-06-01",
            "content-type":      "application/json",
        }

        async with httpx.AsyncClient(timeout=LLM_TIMEOUT) as client:
            async with client.stream("POST", self.url, headers=headers, json=payload) as response:
                async for line in response.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    raw = line.removeprefix("data:").strip()
                    if raw == "[DONE]":
                        break
                    try:
                        event = json.loads(raw)
                        if event.get("type") == "content_block_delta":
                            yield event["delta"].get("text", "")
                    except json.JSONDecodeError:
                        continue

    async def ainvoke(self, messages: list) -> str:
        system_prompt = next(
            (m["content"] for m in messages if m["role"] == "system"), ""
        )
        user_messages = [
            {"role": m["role"], "content": m["content"]}
            for m in messages if m["role"] != "system"
        ]

        payload = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "stream": False,
            "messages": user_messages,
        }
        if system_prompt:
            payload["system"] = system_prompt

        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }

        async with httpx.AsyncClient(timeout=LLM_TIMEOUT) as client:
            response = await client.post(self.url, headers=headers, json=payload)
            response.raise_for_status()
            data = response.json()

        return "".join(
            item.get("text", "")
            for item in data.get("content", [])
            if item.get("type") == "text"
        )


# ──────────────────────────────────────────────────────────────────────────────
#  Google Gemini
# ──────────────────────────────────────────────────────────────────────────────

class GoogleLLM(BaseLLM):
    def __init__(self, cfg: LLMConfig):
        self.client      = genai.Client(api_key=cfg.api_key or os.getenv("GOOGLE_API_KEY"))
        self.model       = cfg.model_name
        self.temperature = cfg.temperature
        self.max_tokens  = cfg.max_tokens

    async def astream(self, messages: list):
        system_prompt = next(
            (m["content"] for m in messages if m["role"] == "system"), ""
        )

        # system 제외한 나머지를 google-genai Content 형식으로 변환
        contents = [
            types.Content(
                role="user" if m["role"] == "user" else "model",
                parts=[types.Part(text=m["content"])],
            )
            for m in messages if m["role"] != "system"
        ]

        config = types.GenerateContentConfig(
            temperature=self.temperature,
            max_output_tokens=self.max_tokens,
            system_instruction=system_prompt or None,
        )

        # 동기 스트리밍을 비동기로 래핑
        import asyncio
        loop = asyncio.get_event_loop()
        stream = await loop.run_in_executor(
            None,
            lambda: self.client.models.generate_content_stream(
                model=self.model,
                contents=contents,
                config=config,
            )
        )

        for chunk in stream:
            if chunk.text:
                yield chunk.text

    async def ainvoke(self, messages: list) -> str:
        system_prompt = next(
            (m["content"] for m in messages if m["role"] == "system"), ""
        )

        contents = [
            types.Content(
                role="user" if m["role"] == "user" else "model",
                parts=[types.Part(text=m["content"])],
            )
            for m in messages if m["role"] != "system"
        ]

        config = types.GenerateContentConfig(
            temperature=self.temperature,
            max_output_tokens=self.max_tokens,
            system_instruction=system_prompt or None,
        )

        import asyncio
        loop = asyncio.get_event_loop()
        response = await loop.run_in_executor(
            None,
            lambda: self.client.models.generate_content(
                model=self.model,
                contents=contents,
                config=config,
            )
        )

        return response.text or ""

# ──────────────────────────────────────────────────────────────────────────────
#  Provider Factory
# ──────────────────────────────────────────────────────────────────────────────

class LLMProvider:
    _MAP = {
        "openai":    OpenAILLM,
        "ollama":    OllamaLLM,
        "anthropic": AnthropicLLM,
        "google":    GoogleLLM
    }

    @staticmethod
    def get_model(config) -> BaseLLM:
        cls = LLMProvider._MAP.get(config.llm.provider)
        if not cls:
            raise ValueError(
                f"[{config.id}] 지원하지 않는 LLM 공급자: {config.llm.provider}"
            )
        return cls(config.llm)      # LLMConfig 전체를 전달
    
if __name__ == "__main__":
    import asyncio
    from dotenv import load_dotenv
    load_dotenv()

    from app.factories.config import CONFIGS

    async def test():
        print("=== TEST START ===")

        # 사내망 Ollama 는 이 서버에서 안 닿으므로 기본은 로컬 vLLM 이다.
        config  = CONFIGS[os.getenv("TEST_CONFIG", "vllm_config")]
        llm_cfg = config.llm

        messages = [
            {"role": "system", "content": config.prompt.fallback_system_prompt},
            {"role": "user",   "content": "CNC에서 0100 알람이 무엇인가요?"},
        ]

        cls = LLMProvider._MAP.get(llm_cfg.provider)
        llm = cls(llm_cfg)

        async for token in llm.astream(messages):
            print(token, end="", flush=True)

        print("\n=== TEST DONE ===")

    asyncio.run(test())
