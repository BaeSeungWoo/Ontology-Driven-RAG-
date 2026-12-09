"""GPU-side query encoding and candidate scoring for the Windows retrieval process."""

import asyncio
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import logging
import os
from time import monotonic, perf_counter
from typing import Annotated

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .memory import memory_snapshot
from .models import Models


log = logging.getLogger(__name__)
GIB = 1024 ** 3


class Encode(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16000)]


class Rerank(Encode):
    texts: list[Annotated[str, Field(min_length=1)]] = Field(min_length=1, max_length=64)


def setting(name, default, minimum=0):
    value = int(os.getenv(f"THREEWAY_{name}", default))
    if value < minimum:
        raise ValueError(f"THREEWAY_{name} must be >= {minimum}")
    return value


class Inference:
    def __init__(self, models_factory=Models, memory=memory_snapshot):
        self.models_factory = models_factory
        self.memory = memory
        self.models = None
        self.headroom = setting("HEADROOM_BYTES", GIB)
        self.queue_limit = setting("QUEUE_SIZE", 4)
        self.wait_seconds = setting("QUEUE_WAIT_SECONDS", 30, 1)
        self.run_seconds = setting("SEARCH_TIMEOUT_SECONDS", 180, 1)
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="threeway-inference")
        self.active = False
        self.waiting = deque()
        self.closing = False

    def _infer(self, payload):
        if self.memory()["available_bytes"] < self.headroom:
            raise HTTPException(503, "insufficient_memory")
        load_s = 0.0
        if self.models is None:
            start = perf_counter()
            models = self.models_factory()
            try:
                cuda = models.device.startswith("cuda")
                cold_bytes = setting("MODEL_LOAD_BYTES", (2 if cuda else 9) * GIB)
                if self.memory()["available_bytes"] < self.headroom + cold_bytes:
                    raise HTTPException(503, "insufficient_memory")
                if cuda:
                    import torch
                    free, _ = torch.cuda.mem_get_info(models.device)
                    if free < setting("MODEL_VRAM_BYTES", 9 * GIB):
                        raise HTTPException(503, "insufficient_model_vram")
                models.warmup()
            except Exception:
                models.close()
                raise
            self.models = models
            load_s = perf_counter() - start
        if isinstance(payload, Rerank):
            return JSONResponse({"scores": self.models.rerank(payload.question, payload.texts)})
        return JSONResponse({
            "dense": self.models.embed(payload.question).tolist(),
            "page": self.models.page_query(payload.question).tolist(),
            "model_load_s": load_s,
        })

    async def _wait(self, future, request, seconds, timeout_reason):
        deadline = monotonic() + seconds
        while not future.done():
            if await request.is_disconnected():
                raise HTTPException(499, "request_cancelled")
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise HTTPException(504, timeout_reason)
            await asyncio.wait([future], timeout=min(remaining, 0.25))
        return future.result()

    def _release(self):
        if self.waiting and not self.closing:
            self.waiting.popleft().set_result(None)
        else:
            self.active = False

    async def run(self, payload, request):
        if self.closing:
            raise HTTPException(503, "worker_shutdown")
        loop = asyncio.get_running_loop()
        if self.active:
            if len(self.waiting) >= self.queue_limit:
                raise HTTPException(429, "queue_full")
            turn = loop.create_future()
            self.waiting.append(turn)
            try:
                await self._wait(turn, request, self.wait_seconds, "queue_timeout")
            except BaseException:
                if turn in self.waiting:
                    self.waiting.remove(turn)
                else:
                    self._release()
                raise
        else:
            self.active = True
        try:
            if self.closing:
                raise HTTPException(503, "worker_shutdown")
            job = loop.run_in_executor(self.pool, self._infer, payload)
        except BaseException:
            self._release()
            raise

        def complete(future):
            # Even after a disconnect, the native operation owns the slot until completion.
            if not future.cancelled():
                future.exception()
            self._release()

        job.add_done_callback(complete)
        try:
            return await self._wait(job, request, self.run_seconds, "inference_timeout")
        except HTTPException:
            raise
        except Exception as exc:
            log.exception("3way inference failed")
            raise HTTPException(503, "inference_unavailable") from exc

    async def close(self):
        self.closing = True
        for turn in self.waiting:
            turn.set_exception(HTTPException(503, "worker_shutdown"))
        await asyncio.to_thread(self.pool.shutdown, wait=True, cancel_futures=True)
        if self.models is not None:
            self.models.close()
            self.models = None


def create_app(state=None):
    state = state or Inference()

    @asynccontextmanager
    async def lifespan(_):
        yield
        await state.close()

    api = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)

    @api.get("/health")
    async def health():
        return {"service": "threeway-inference", "online": not state.closing,
                "models_loaded": state.models is not None, "models": state.models.metadata if state.models else {},
                "active": state.active, "queue_depth": len(state.waiting),
                "queue_limit": state.queue_limit, "memory": state.memory()}

    @api.post("/encode")
    async def encode(payload: Encode, request: Request):
        return await state.run(payload, request)

    @api.post("/rerank")
    async def rerank(payload: Rerank, request: Request):
        return await state.run(payload, request)

    return api


app = create_app()
