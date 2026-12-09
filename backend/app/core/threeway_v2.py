"""Keep g3w in a local worker and forward its JSON-lines answer events."""

import asyncio
from contextlib import aclosing
import json
import os
from pathlib import Path
import subprocess
import sys

from fastapi import HTTPException

from app.factories.config import CONFIGS


MODE = "3wayVer2"
ROOT = Path(__file__).resolve().parents[3]
DATA = ROOT / "pipeline/data/3way"
DEFAULT_BUNDLE = DATA / "releases/yunam-m005-bge-m3-5b4f52f20f04-input"
WORKER = ROOT / "services/threeway_v2/worker.py"
_lock = asyncio.Lock()
_worker = None


def supports_threeway(factory_id: str, machine_code: str) -> bool:
    return factory_id == "yunam" and machine_code == "M005"


def start_worker():
    bundle = Path(os.environ.get("THREEWAY_V2_DATA_ROOT", DEFAULT_BUNDLE)).resolve()
    required = ("data/dhf8000_all/page_offsets.json", "index/dhf8000_all/manifest.json",
                "cache/dhf8000_all/all_pages.pt", "cache/dhf8000_all/all_pages.meta.parquet")
    if not all((bundle / name).is_file() for name in required):
        raise HTTPException(503, "3way의 로컬 DHF8000 색인을 찾을 수 없습니다. THREEWAY_V2_DATA_ROOT를 확인해 주세요.")
    model = CONFIGS["vllm_config"].llm
    env = {**os.environ, "PYTHONUTF8": "1",
           "PYTHONPATH": os.pathsep.join(filter(None, (os.environ.get("PYTHONPATH"), str(DATA / "runtime_deps"))))}
    defaults = {
        "GRAPHRAG_LLM_BASE_URL": model.base_url, "GRAPHRAG_LLM_MODEL": model.model_name,
        "GRAPHRAG_REWRITE_CACHE": str(bundle / "cache/rewrite.json"),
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


async def stop_threeway_v2():
    global _worker
    worker, _worker = _worker, None
    if worker is None:
        return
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


async def worker_events(operation, **payload):
    global _worker
    if _lock.locked():
        raise HTTPException(429, "3way가 다른 질문을 처리하고 있습니다.")
    async with _lock:
        completed = False
        try:
            if _worker is None or _worker.poll() is not None:
                await stop_threeway_v2()
                _worker = start_worker()
            worker = _worker
            # 워커에 operation="stream"과 질문을 json 한줄로 보냄
            worker.stdin.write((json.dumps({"operation": operation, **payload}) + "\n").encode("ascii"))
            worker.stdin.flush()
            while True:
                line = await asyncio.wait_for(asyncio.to_thread(worker.stdout.readline), timeout=600)
                event = json.loads(line)
                if event["type"] in {"result", "error"}:
                    completed = True
                    if event["type"] == "error":
                        raise HTTPException(502, event["data"])
                    yield event
                    return
                if event["type"] in {"token", "replace"}:
                    yield event
        except TimeoutError as exc:
            raise HTTPException(504, "로컬 3way 응답 시간이 초과되었습니다.") from exc
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise HTTPException(503, "로컬 3way 작업 프로세스와 통신하지 못했습니다.") from exc
        finally:
            if not completed:
                await stop_threeway_v2()


async def invoke(operation, **payload):
    async with aclosing(worker_events(operation, **payload)) as events:
        return (await anext(events))["data"]


async def search_threeway_v2(question, *, filenames=None, top_k=5):
    result = await invoke("search", question=question, filenames=filenames, top_k=top_k)
    return result["items"]


def answer_metadata(result):
    chunks = [
        {"index": index, "retrieval_rank": index, "document": item["text"],
         "metadata": {**item["metadata"], "source_kind": "threeway", "chunk_id": item["id"]},
         "threeway_branch": item["branch"]}
        for index, item in enumerate(result["items"], 1)
    ]
    return {"chunks": chunks, "images": [], "tables": [], "threeway_retrieved": result["retrieved"],
            "threeway_source_order": result["source_order"]}


async def answer_threeway_v2(question):
    result = await invoke("answer", question=question)
    return {"answer": result["answer"], "metadata": answer_metadata(result)}


async def stream_threeway_v2(question):
    async with aclosing(worker_events("stream", question=question)) as events:
        async for event in events:
            if event["type"] == "result":
                result = event["data"]
                yield {"type": "replace", "data": result["answer"]}
                yield {"type": "metadata", "data": answer_metadata(result)}
            else:
                yield event
