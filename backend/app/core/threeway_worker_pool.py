"""Schedule local 3way workers by bundle within the server's memory budget."""

import asyncio
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass
import logging
from pathlib import Path
from subprocess import Popen
from time import monotonic

from fastapi import HTTPException


log = logging.getLogger(__name__)
GIB = 2 ** 30


@dataclass(eq=False)
class Request:
    bundle: Path
    queued_at: float
    admitted: asyncio.Future
    ready: asyncio.Future


class WorkerPool:
    def __init__(self, prepare, stop, *, available_bytes, max_workers=2, max_active=1,
                 queue_size=4, queue_timeout=120, worker_bytes=7 * GIB, headroom_bytes=GIB):
        if (not 1 <= max_active <= max_workers or queue_size < 1 or queue_timeout <= 0
                or worker_bytes <= 0 or headroom_bytes < 0):
            raise ValueError("Invalid 3way worker pool limits")
        self.prepare = prepare
        self.stop = stop
        self.available_bytes = available_bytes
        self.max_workers = max_workers
        self.max_active = max_active
        self.queue_size = queue_size
        self.queue_timeout = queue_timeout
        self.worker_bytes = worker_bytes
        self.headroom_bytes = headroom_bytes
        self.waiting: deque[Request] = deque()
        self.idle: dict[Path, Popen] = {}
        self.active: dict[Path, Popen | None] = {}
        self.retiring: set[asyncio.Task] = set()
        self.unstopped: list[Popen] = []
        self.loading: tuple[Request, asyncio.Task] | None = None
        self.retry: asyncio.TimerHandle | None = None
        self.closed = False

    async def acquire(self, bundle: Path) -> Popen:
        async with self.admission(bundle) as (_, ready):
            return await asyncio.shield(ready)

    @asynccontextmanager
    async def admission(self, bundle: Path):
        """Wait for a slot, then expose whether it needs a new worker and its readiness."""
        if self.closed:
            raise HTTPException(503, "3way 워커 풀이 종료 중입니다.")
        self._dispatch()
        if len(self.waiting) >= self.queue_size:
            raise HTTPException(429, "3way 대기열이 가득 찼습니다.")
        loop = asyncio.get_running_loop()
        request = Request(bundle, monotonic(), loop.create_future(), loop.create_future())
        self.waiting.append(request)
        self._dispatch()
        try:
            try:
                async with asyncio.timeout(self.queue_timeout):
                    loading = await asyncio.shield(request.admitted)
            except TimeoutError as exc:
                raise HTTPException(504, "3way 워커 대기 시간이 초과되었습니다.") from exc
            yield loading, request.ready
        except BaseException:
            if request in self.waiting:
                self.waiting.remove(request)
            if request.ready.done() and not request.ready.cancelled() and request.ready.exception() is None:
                # A cancellation can arrive after a grant but before the caller sees it.
                self.release(bundle, request.ready.result())
            request.admitted.cancel()
            request.ready.cancel()
            self._dispatch()
            raise

    def release(self, bundle: Path, worker: Popen, *, reusable: bool = True) -> None:
        if self.active.get(bundle) is not worker:
            return
        del self.active[bundle]
        if reusable and worker.poll() is None:
            self.idle[bundle] = worker
        else:
            self._retire(worker)
        self._dispatch()

    def _admit(self, request: Request, *, loading: bool) -> None:
        self.waiting.remove(request)
        request.admitted.set_result(loading)
        log.info("3way worker admitted bundle=%s wait_s=%.3f", request.bundle, monotonic() - request.queued_at)

    def _dispatch(self) -> None:
        # All pool state changes happen on the backend event loop without an await.
        if self.closed:
            return
        for worker in tuple(self.unstopped):
            if worker.poll() is not None:
                self.unstopped.remove(worker)
                self._retire(worker)
        for request in tuple(self.waiting):
            if len(self.active) >= self.max_active:
                break
            bundle = request.bundle
            if bundle in self.active:
                continue
            worker = self.idle.get(bundle)
            available = self.available_bytes()
            if worker and worker.poll() is not None:
                self._retire(self.idle.pop(bundle))
                continue
            if worker and available >= self.headroom_bytes:
                self._admit(request, loading=False)
                self.active[bundle] = self.idle.pop(bundle)
                request.ready.set_result(worker)
                continue
            if self.loading is not None or self.retiring or self.unstopped:
                continue
            if (worker or len(self.active) + len(self.idle) >= self.max_workers
                    or available < self.worker_bytes + self.headroom_bytes):
                oldest = next((key for key in self.idle if key != bundle), None)
                if oldest is not None:
                    log.info("3way evicting idle worker bundle=%s available_bytes=%d", oldest, available)
                    self._retire(self.idle.pop(oldest))
                continue
            self._admit(request, loading=True)
            self.active[bundle] = None
            self.loading = (request, asyncio.create_task(self._load(request)))
        if self.waiting and self.retry is None:
            self.retry = asyncio.get_running_loop().call_later(0.5, self._retry)

    def _retry(self) -> None:
        self.retry = None
        self._dispatch()

    async def _load(self, request: Request) -> None:
        started = monotonic()
        bundle = request.bundle
        try:
            worker = await self.prepare(bundle)
            log.info("3way worker ready bundle=%s prepare_s=%.3f", bundle, monotonic() - started)
            if self.closed:
                self._retire(worker)
            elif self.available_bytes() < self.headroom_bytes:
                self._retire(worker)
                if not request.ready.done():
                    request.ready.set_exception(HTTPException(503, "3way 워커를 실행할 여유 메모리가 부족합니다."))
            elif request.ready.cancelled():
                self.idle[bundle] = worker
            else:
                self.active[bundle] = worker
                request.ready.set_result(worker)
                return
        except Exception as exc:
            log.exception("3way worker preparation failed bundle=%s", bundle)
            if not request.ready.done():
                error = exc if isinstance(exc, HTTPException) else HTTPException(503, "3way 워커를 준비하지 못했습니다.")
                request.ready.set_exception(error)
        finally:
            if self.active.get(bundle) is None:
                self.active.pop(bundle, None)
            self.loading = None
            self._dispatch()

    def _retire(self, worker: Popen) -> None:
        task = asyncio.create_task(self._finish_stop(worker))
        self.retiring.add(task)

    async def _finish_stop(self, worker: Popen) -> None:
        try:
            await self.stop(worker)
        except Exception:
            log.exception("3way worker termination failed")
            if worker.poll() is None:
                self.unstopped.append(worker)
        finally:
            self.retiring.discard(asyncio.current_task())
            self._dispatch()

    async def close(self) -> None:
        self.closed = True
        if self.retry is not None:
            self.retry.cancel()
            self.retry = None
        while self.waiting:
            request = self.waiting.popleft()
            request.admitted.set_result(False)
            request.ready.set_exception(HTTPException(503, "3way 워커 풀이 종료 중입니다."))
        if self.loading is not None:
            request, task = self.loading
            if not request.ready.done():
                request.ready.set_exception(HTTPException(503, "3way 워커 풀이 종료 중입니다."))
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.loading = None
        for worker in (*self.idle.values(), *self.active.values(), *self.unstopped):
            if worker is not None:
                self._retire(worker)
        self.idle.clear()
        self.active.clear()
        self.unstopped.clear()
        if self.retiring:
            await asyncio.gather(*self.retiring)
