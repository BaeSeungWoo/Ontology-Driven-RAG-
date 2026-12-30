"""Keep g3w in a local worker and forward its JSON-lines answer events."""

import asyncio
from contextlib import aclosing
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
from time import monotonic

from fastapi import HTTPException
import psutil

from app.core.answer_format import ANSWER_FORMAT, normalize_answer
from app.core.threeway_citation_sources import pdf_name_key, registered_pdf_sources, update_citation_pages
from app.core.threeway_worker_pool import GIB, WorkerPool
from app.factories.config import CONFIGS
from app.factories.machines import load_machine_info
from pipeline.ingestion.machine_resolver import machine_documents
from services.threeway_v2.src.graphrag3way.bundle import read_bundle


MODE = "3wayVer2"
ROOT = Path(__file__).resolve().parents[3]
DATA = ROOT / "pipeline/data"
WORKER = ROOT / "services/threeway_v2/worker.py"
WORKER_TIMEOUT = 600
log = logging.getLogger(__name__)
_pool: WorkerPool | None = None


def controller_description_catalog(machine):
    groups = machine.get("document")
    if not isinstance(groups, dict):
        return {}
    descriptions = {}
    for entry in groups.get("controller") or []:
        if not isinstance(entry, dict):
            continue
        name, description = entry.get("filename"), entry.get("description")
        if isinstance(name, str) and name.strip() and isinstance(description, str) and description.strip():
            descriptions.setdefault(pdf_name_key(name), set()).add(description.strip())
    return {name: next(iter(values)) for name, values in descriptions.items() if len(values) == 1}


def add_controller_descriptions(metadata, catalog):
    matched = {}
    for group in ("chunks", "used_chunks"):
        for chunk in metadata.get(group) or []:
            source = chunk.get("metadata") if isinstance(chunk, dict) else None
            name = source.get("source_doc_name") if isinstance(source, dict) else None
            if isinstance(name, str) and (description := catalog.get(pdf_name_key(name))):
                matched[name] = description
    if matched:
        metadata["controller_descriptions"] = matched
    else:
        metadata.pop("controller_descriptions", None)


def supports_threeway(factory_id: str, machine_code: str, machine: dict) -> bool:
    try:
        registered_bundle(factory_id, machine_code, machine)
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return True


def bundle_for(factory_id: str, machine_code: str) -> Path:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", factory_id) or not re.fullmatch(r"M[0-9]+", machine_code):
        raise ValueError("3way 공장 또는 장비 코드를 확인해 주세요.")
    bundle = DATA / factory_id / "threeway_v2" / machine_code
    if (factory_id, machine_code) == ("yunam", "M005"):
        bundle = Path(os.environ.get("THREEWAY_V2_DATA_ROOT") or bundle)
    return bundle.resolve()


def registered_bundle(factory_id: str, machine_code: str, machine: dict) -> Path:
    bundle = bundle_for(factory_id, machine_code)
    expected = {name.casefold() for group in ("manual", "controller") for name in machine_documents(machine, group)}
    if not expected:
        raise ValueError("장비에 매뉴얼 또는 컨트롤러 문서가 등록되지 않았습니다.")
    legacy = WORKER.with_name("documents.json") if (factory_id, machine_code) == ("yunam", "M005") else None
    _, docs = read_bundle(bundle, legacy_catalog=legacy)
    if {doc["filename"].casefold() for doc in docs} != expected:
        raise ValueError("3way 번들의 PDF 목록이 장비 등록 문서와 일치하지 않습니다.")
    return bundle


def start_worker(bundle):
    model = CONFIGS["vllm_config"].llm
    env = {**os.environ, "PYTHONUTF8": "1", "GRAPHRAG_REWRITE_CACHE": str(bundle / "cache/rewrite.json"),
           "PYTHONPATH": os.pathsep.join(filter(None, (os.environ.get("PYTHONPATH"), str(DATA / "3way/runtime_deps"))))}
    defaults = {
        "GRAPHRAG_LLM_BASE_URL": model.base_url, "GRAPHRAG_LLM_MODEL": model.model_name,
        "GRAPHRAG_ANSWER_TOKENS": str(model.max_tokens),
        "GRAPHRAG_ANSWER_NOTE": "Answer in Korean.", "GRAPHRAG_PROMPTS": "v2",
        "GRAPHRAG_TABLE_ROWS": "records", "GRAPHRAG_A_REWRITE": "1", "GRAPHRAG_B_REWRITE": "1",
        "GRAPHRAG_A_POOL": "20", "GRAPHRAG_C_SELECT": "rerank", "GRAPHRAG_C_TABLES": "1",
        "GRAPHRAG_C_NEAR_A": "1", "GRAPHRAG_RERANKER": "BAAI/bge-reranker-v2-m3",
        "GRAPHRAG_ID_HOP": "3", "GRAPHRAG_ID_CHECK": "1",
    }
    for key, value in defaults.items():
        env.setdefault(key, value)
    return subprocess.Popen(
        [env.get("THREEWAY_V2_PYTHON", sys.executable), "-u", str(WORKER), str(bundle)],
        env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )


async def stop_worker(worker):
    if worker.poll() is None and os.name == "nt":
        await asyncio.to_thread(
            subprocess.run, ["taskkill", "/PID", str(worker.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    if worker.poll() is None:
        worker.kill()
    await asyncio.to_thread(worker.wait)
    worker.stdin.close()
    worker.stdout.close()


def send_request(worker, operation, **payload):
    worker.stdin.write((json.dumps({"operation": operation, **payload}) + "\n").encode("ascii"))
    worker.stdin.flush()


async def read_event(worker):
    async with asyncio.timeout(WORKER_TIMEOUT):
        line = await asyncio.to_thread(worker.stdout.readline)
    return json.loads(line)


async def prepare_worker(bundle):
    worker = start_worker(bundle)
    try:
        send_request(worker, "prepare")
        event = await read_event(worker)
        if event["type"] == "error":
            raise HTTPException(502, event["data"])
        if event["type"] != "ready":
            raise ValueError("3way worker did not acknowledge preparation")
    except TimeoutError as exc:
        await stop_worker(worker)
        raise HTTPException(504, "로컬 3way 워커 준비 시간이 초과되었습니다.") from exc
    except BaseException:
        await stop_worker(worker)
        raise
    return worker


def worker_pool():
    global _pool
    if _pool is None:
        _pool = WorkerPool(
            prepare_worker, stop_worker, available_bytes=lambda: psutil.virtual_memory().available,
            max_workers=int(os.getenv("THREEWAY_V2_MAX_WORKERS", "2")),
            max_active=int(os.getenv("THREEWAY_V2_MAX_ACTIVE", "1")),
            queue_size=int(os.getenv("THREEWAY_V2_QUEUE_SIZE", "4")),
            queue_timeout=int(os.getenv("THREEWAY_V2_QUEUE_TIMEOUT", "120")),
            worker_bytes=int(os.getenv("THREEWAY_V2_WORKER_GIB", "7")) * GIB,
            headroom_bytes=int(os.getenv("THREEWAY_V2_HEADROOM_GIB", "1")) * GIB,
        )
    return _pool


async def stop_threeway_v2():
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


async def worker_events(operation, *, factory_id: str, machine_code: str, threeway_rules=None, **payload):
    started = monotonic()
    try:
        machine = load_machine_info(factory_id=factory_id).get(machine_code, {})
        bundle = registered_bundle(factory_id, machine_code, machine)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(409, "선택한 공장과 장비에 맞는 3way 번들이 준비되지 않았습니다.") from exc
    pool = worker_pool()
    if operation == "stream":
        yield {"type": "progress", "data": {"stage": "worker_queue", "message": "3way 검색 순서를 기다리는 중"}}
    async with pool.admission(bundle) as (loading, ready):
        show_loading = loading and operation == "stream"
        if show_loading:
            yield {"type": "metadata", "data": {"threeway_phase": "loading_index"}}
            yield {"type": "progress", "data": {"stage": "loading_index", "message": "답변에 필요한 자료를 불러오는 중"}}
        worker = await asyncio.shield(ready)
    completed = False
    first_fragment = False
    try:
        if operation in {"answer", "stream"}:
            payload["answer_format"] = ANSWER_FORMAT
        if threeway_rules:
            keys = ("rewrite",) if operation == "search" else ("rewrite", "draft1", "draft2", "synth", "answer_format")
            payload["threeway_rules"] = {key: threeway_rules[key] for key in keys}
        send_request(worker, operation, **payload)
        if show_loading:
            yield {"type": "metadata", "data": {"threeway_phase": "answering"}}
        while True:
            event = await read_event(worker)
            if event["type"] in {"result", "error"}:
                completed = True
                if event["type"] == "error":
                    raise HTTPException(502, event["data"])
                break
            if event["type"] == "progress" and operation == "stream":
                yield event
            elif event["type"] in {"token", "replace"}:
                if not first_fragment and event["data"].strip():
                    log.info("3way first fragment bundle=%s elapsed_s=%.3f", bundle, monotonic() - started)
                    first_fragment = True
                yield event
    except TimeoutError as exc:
        raise HTTPException(504, "로컬 3way 응답 시간이 초과되었습니다.") from exc
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(503, "로컬 3way 작업 프로세스와 통신하지 못했습니다.") from exc
    finally:
        pool.release(bundle, worker, reusable=completed)
    if operation in {"answer", "stream"}:
        result = event["data"]
        metadata = answer_metadata(result)
        add_controller_descriptions(metadata, controller_description_catalog(machine))
        sources = registered_pdf_sources(DATA, factory_id, machine)
        await asyncio.to_thread(update_citation_pages, metadata, result["answer"], sources)
        event["data"] = {"answer": normalize_answer(result["answer"]), "metadata": metadata}
    yield event


async def invoke(operation, **payload):
    async with aclosing(worker_events(operation, **payload)) as events:
        return (await anext(events))["data"]


async def search_threeway_v2(question, *, factory_id: str, machine_code: str, filenames=None, top_k=5, threeway_rules=None):
    result = await invoke("search", question=question, filenames=filenames, top_k=top_k,
                          factory_id=factory_id, machine_code=machine_code, threeway_rules=threeway_rules)
    return result["items"]


def answer_metadata(result):
    chunks = [
        {"index": item["index"], "retrieval_rank": item["index"], "document": item["text"],
         "metadata": {**item["metadata"], "source_kind": "threeway", "chunk_id": item["id"]},
         "threeway_branch": item["branch"]}
        for item in result["items"]
    ]
    used = {int(i) for i in re.findall(r"\[chunk:(\d+)\]", result["answer"], re.I)}
    metadata = {"chunks": chunks, "used_chunks": [chunk for chunk in chunks if chunk["index"] in used],
                "images": [], "tables": [], "threeway_retrieved": result["retrieved"],
                "threeway_source_order": result["source_order"]}
    for key in ("threeway_i_relations", "threeway_citation_stats"):
        if key in result:
            metadata[key] = result[key]
    return metadata


async def answer_threeway_v2(question, *, factory_id: str, machine_code: str, threeway_rules=None):
    return await invoke("answer", question=question, factory_id=factory_id, machine_code=machine_code,
                        threeway_rules=threeway_rules)


async def stream_threeway_v2(question, *, factory_id: str, machine_code: str, threeway_rules=None):
    async with aclosing(worker_events("stream", question=question, factory_id=factory_id, machine_code=machine_code,
                                      threeway_rules=threeway_rules)) as events:
        async for event in events:
            if event["type"] == "result":
                result = event["data"]
                yield {"type": "replace", "data": result["answer"]}
                yield {"type": "metadata", "data": result["metadata"]}
            else:
                yield event
