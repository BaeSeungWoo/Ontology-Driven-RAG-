"""GPU inference used by the app's local V/M/I retrieval worker."""

from functools import lru_cache
import os

import httpx
import numpy as np


class GPUInferenceError(RuntimeError):
    pass


class GPUClient:
    def __init__(self):
        self.http = httpx.Client(
            base_url=os.environ.get("THREEWAY_MERGE_URL", "http://192.168.1.179:8112"),
            timeout=httpx.Timeout(220, connect=5), trust_env=False,
        )

    def _post(self, path, payload):
        try:
            response = self.http.post(path, json=payload)
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPStatusError as exc:
            raise GPUInferenceError(f"3way GPU {path} 요청 실패 (HTTP {exc.response.status_code}).") from exc
        except httpx.RequestError as exc:
            raise GPUInferenceError(f"3way GPU {path} 통신 실패. THREEWAY_MERGE_URL과 GPU 서비스 연결을 확인해 주세요.") from exc
        except ValueError as exc:
            raise GPUInferenceError(f"3way GPU {path}의 JSON 응답을 읽을 수 없습니다.") from exc
        if not isinstance(data, dict):
            raise GPUInferenceError(f"3way GPU {path}의 응답 형식이 잘못되었습니다.")
        return data

    @lru_cache(maxsize=2)  # The branches reuse the original question and its manual-term rewrite.
    def encode(self, question):
        data = self._post("/encode", {"question": question})
        try:
            dense = np.asarray(data["dense"], dtype=np.float32)
            page = np.asarray(data["page"], dtype=np.float32)
            if (dense.shape != (1024,) or not np.isfinite(dense).all() or not dense.any()
                    or page.ndim != 2 or page.shape[1] != 128 or len(page) == 0
                    or not np.isfinite(page).all()):
                raise ValueError("invalid dense or page embedding")
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise GPUInferenceError("3way GPU /encode의 질문 임베딩 형식이 잘못되었습니다.") from exc
        return dense, page

    def encode_query(self, question):
        import torch
        return torch.from_numpy(self.encode(question)[1])

    def rerank(self, question, texts):
        scores = []
        for start in range(0, len(texts), 64):
            batch = texts[start:start + 64]
            data = self._post("/rerank", {"question": question, "texts": batch})
            try:
                values = np.asarray(data["scores"], dtype=np.float32)
                if values.shape != (len(batch),) or not np.isfinite(values).all():
                    raise ValueError("invalid candidate scores")
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise GPUInferenceError("3way GPU /rerank의 후보 점수 형식이 잘못되었습니다.") from exc
            scores.extend(values.tolist())
        return scores
