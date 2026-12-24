# backend/app/main.py

import json
from contextlib import aclosing, asynccontextmanager
import uvicorn
import sys
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.factories.config import CONFIGS, get_factory_config
from app.factories.machines import PROMPT_FACTORIES, request_factory
from app.core.memory_manager import completed_history
from app.core import answer_jobs
from app.core.rag_repetition import RepeatedAnswerError
from app.core.document_action import document_reply
from app.core.question_scope import check_question_scope
from app.core.threeway_prompts import validate_threeway_rules
from app.core.threeway_v2 import MODE as THREEWAY_V2_MODE, answer_threeway_v2, stop_threeway_v2
from app.service import JudgeRAGService
from app.core.question_recommendations import recommend_questions, run_until_disconnect
from app.security.validate_code import cms_machine_code, session_machine_code, validate_code
from app.core.machine_readiness import require_machine_ready
from app.routers.promptRouter import promptRouter
from app.routers.historyRouter import historyRouter
from app.routers.dailyReportRouter import dailyReportRouter
from app.routers.documentRouter import documentRouter
from app.routers.figureRouter import figureRouter
from app.routers.alarmRouter import alarmRouter
from app.routers.cmsRouter import cmsRouter
from app.routers.mesRouter import mesRouter
from app.routers.voiceRouter import voiceRouter
from app.routers.ladderRouter import ladderRouter
from app.routers.knowledgeGraphRouter import knowledgeGraphRouter



from .database import database
from .database.thread_pool_manager import initialize_thread_pools, get_db_thread_pool, get_api_thread_pool

@asynccontextmanager
async def lifespan(_app):
    try:
        yield
    finally:
        await stop_threeway_v2()


app = FastAPI(title="WAFF Ontology-Driven RAG System", lifespan=lifespan)

ASSET_ROOT = ROOT_DIR / "pipeline" / "data"
if ASSET_ROOT.exists():
    app.mount("/assets", StaticFiles(directory=ASSET_ROOT), name="assets")

# Frontend(Next.js)에서 오는 브라우저 요청 허용
app.add_middleware(
    CORSMiddleware,
    # allow_origins=[
    #     "http://localhost:3000",
    #     "http://127.0.0.1:3000",
    # ],
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Accept-Ranges", "Content-Range", "Content-Encoding"],
)

# 미리 생성하지 않고 요청 시 초기화
services: dict[tuple[str, str], JudgeRAGService] = {}

def get_service(model_key: str, factory_id: str = "yunam") -> JudgeRAGService:
    key = (factory_id, model_key)
    if key not in services:
        services[key] = JudgeRAGService(get_factory_config(model_key, factory_id))
    return services[key]

# nginx 등 리버스 프록시 대응
def get_client_ip_nginx(request: Request) -> str:
    # 프록시 서버 헤더 확인 (확인용 출력 문구)
    # print("--- [모든 헤더 출력 시작] ---")
    # for header_name, header_value in request.headers.items():
    #     print(f"{header_name}: {header_value}")
    # print("--- [모든 헤더 출력 끝] ---")

    forwarded = request.headers.get("X-Forwarded-For")
    # 헤더 있으면 헤더 안 ip 출력
    if forwarded:
        return forwarded.split(",")[0].strip()
    # 프록시 헤더 x 시 기존 ip 출력
    return request.client.host if request.client else "Unknown IP"

class SelectedCitation(BaseModel):
    message_id: int
    chunk_index: int


class ChatRequest(BaseModel):
    selected_citation: SelectedCitation | None = None
    background: bool = False
    retry_message_id: int | None = None
    machine_code: str | None = None
    session_id: str
    question: str
    mode: str = "base"          # base | rag | graph
    prompt_id: str = "tech_expert"
    persona_type: str = "operator"
    prompt_no: int | None = None
    restore_memory: bool = False


class RecommendationRequest(BaseModel):
    machine_code: str | None = None
    llm_model: Literal["ollama_config", "vllm_config"] = "ollama_config"
    source: Literal["manual", "ladder", "electrical", "cms_manager"] = "manual"
    session_id: str | None = None
    question: str = Field(default="", max_length=10000)
    answer: str = Field(default="", max_length=50000)


def recommendation_machine_code(request, client_request, service):
    if request.session_id is not None:
        machine_code = validate_code(service.config.id, database.getChatSessionInfo(request.session_id))
    else:
        machine_code = session_machine_code(request.machine_code, service.config.machines)
    require_machine_ready(machine_code, service.config, service.config.machines, mode=request.source)
    return service, machine_code


@app.post("/api/recommendations/context")
def recommendation_context(request: RecommendationRequest, client_request: Request):
    service = get_service(request.llm_model, request_factory(client_request))
    service, machine_code = recommendation_machine_code(request, client_request, service)
    return {"machine_code": machine_code if machine_code != "ALL" else None,
            "machine_name": service.config.machines.get(machine_code, {}).get("machine_name")}


@app.post("/api/recommendations")
async def recommendation_endpoint(request: RecommendationRequest, client_request: Request):
    service = get_service(request.llm_model, request_factory(client_request))
    service, machine_code = recommendation_machine_code(request, client_request, service)
    if not machine_code or machine_code == "ALL":
        return {"questions": [], "message": "현재 장비가 지정되지 않아 추천질문을 만들 수 없습니다."}
    try:
        asked_questions = []
        conversation = []
        if request.session_id is not None:
            rows = database.getChatMessagesBySession(request.session_id)
            conversation = completed_history(rows)
            asked_questions = [message["content"] for message in conversation if message["role"] == "user"]
        if not request.question and not request.answer and not asked_questions:
            generation = service.initial_question_cache.get(service, machine_code, source=request.source)
        else:
            generation = recommend_questions(
                service, machine_code, request.question, request.answer, asked_questions=asked_questions,
                conversation=conversation, source=request.source,
            )
        questions = await run_until_disconnect(client_request, generation)
    except Exception as exc:
        raise HTTPException(status_code=502, detail="추천질문을 생성하지 못했습니다. 다시 시도해 주세요.") from exc
    if questions is None:
        return Response(status_code=204)
    source_label = {"manual": "매뉴얼", "ladder": "래더 정보", "electrical": "DHF8000 전기도면", "cms_manager": "CMS 운영 데이터"}[request.source]
    return {"questions": questions, "message": "" if questions else f"매칭된 {source_label}에서 새롭게 이어갈 추천질문을 찾지 못했습니다.",
            "machine_code": machine_code,
            "machine_name": service.config.machines.get(machine_code, {}).get("machine_name", machine_code)}

@app.post("/api/chat/{factory_id}")
# /chat은 HTTP 스트리밍 포맷만 담당한다.
# 프롬프트 조립, LLM 호출, 메모리 저장은 RAGService.ask_stream()에서 처리한다.
async def chat_endpoint(factory_id: str, request: ChatRequest, client_request: Request):
    if request.mode == "cms" and request.persona_type != "manager":
        raise HTTPException(status_code=400, detail="CMS 모드는 관리자 페르소나에서 사용하세요.")
    # 클라이언트 ip 확인
    # user_ip = get_client_ip_nginx(client_request)
    
    service = get_service(factory_id, request_factory(client_request))
    config = service.config

    session_info = database.getChatSessionInfo(request.session_id)
    effective_machine_code = validate_code(config.id, session_info)
    if request.mode in {"electrical", "cms"}:
        effective_machine_code = cms_machine_code(effective_machine_code, request.machine_code, config.machines)
    if request.mode == "electrical":
        from app.core.electrical_qa import validate_machine
        try:
            validate_machine(config.id, effective_machine_code)
            if not request.question.strip() or len(request.question) > 6000:
                raise ValueError("전기도면 질문은 1~6000자로 입력해 주세요.")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if request.mode == "cms":
        if not effective_machine_code or effective_machine_code == "ALL":
            raise HTTPException(status_code=400, detail="CMS 모드는 현재 장비가 지정되어야 합니다.")
    require_machine_ready(effective_machine_code, config, config.machines, request.mode, request.persona_type)

    if request.mode == THREEWAY_V2_MODE and not request.question.strip():
        raise HTTPException(400, "질문을 입력해 주세요.")

    # 프론트에서는 prompt_no만 전달하고, 실제 사용자 프롬프트 원문은 서버에서 DB 기준으로 조회한다.
    user_prompt = None
    rag_rules = None
    threeway_rules = None
    if request.prompt_no is not None:
        stored = database.getUserPrompt(request.prompt_no)
        if stored is None:
            raise HTTPException(404, "선택한 프롬프트를 불러올 수 없습니다.")
        try:
            preset = json.loads(stored)
        except ValueError:
            preset = None
        if request.mode == THREEWAY_V2_MODE:
            if (config.id not in PROMPT_FACTORIES or not isinstance(preset, dict)
                    or set(preset) != {"threeway_rules"}):
                raise HTTPException(422, "3way Ver2용 저장본을 선택해 주세요.")
            try:
                threeway_rules = validate_threeway_rules(preset["threeway_rules"])
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
        elif isinstance(preset, dict) and "threeway_rules" in preset:
            raise HTTPException(422, "3way Ver2 저장본은 해당 모드에서만 사용할 수 있습니다.")
        elif isinstance(preset, dict) and "rag_rules" in preset:
            if service.config.id not in PROMPT_FACTORIES or not (
                request.mode == "rag" or (request.mode == "repairHistory" and request.persona_type == "operator")
            ):
                raise HTTPException(422, "현재 공장과 모드에서는 RAG 저장본을 적용할 수 없습니다.")
            rag_rules = preset["rag_rules"]
            if not isinstance(rag_rules, dict) or not all(isinstance(v, str) for v in rag_rules.values()):
                raise HTTPException(409, "RAG 지시문 형식이 아닙니다. 설정에서 다시 선택해 주세요.")
        else:
            user_prompt = stored

    async def answer_events():
        show_progress = request.background and request.mode == THREEWAY_V2_MODE
        if request.mode in {"rag", "repairHistory", THREEWAY_V2_MODE}:
            if show_progress:
                yield {"type": "progress", "data": {"stage": "question_analysis", "message": "장비/매뉴얼 확인 중"}}
            scope = await check_question_scope(service, request.question, effective_machine_code,
                                               threeway_rules["scope"] if threeway_rules else None)
            if scope["decision"] == "BLOCK":
                yield {"type": "metadata", "data": {"scope_blocked": True}}
                yield {"type": "token", "data": scope["reason"]}
                return
        if show_progress:
            yield {"type": "progress", "data": {"stage": "document_request", "message": "문서 열기 요청인지 확인하는 중"}}
        reply = await document_reply(service, request, effective_machine_code, ASSET_ROOT, database.documentHistory,
                                     threeway_rules)
        if reply is not None:
            metadata, content = reply
            yield {"type": "metadata", "data": {**metadata, "document_open_request": True}}
            yield {"type": "token", "data": content}
            return
        if request.mode == THREEWAY_V2_MODE and not request.background:
            result = await answer_threeway_v2(request.question, factory_id=config.id, machine_code=effective_machine_code,
                                              threeway_rules=threeway_rules)
            yield {"type": "metadata", "data": result["metadata"]}
            yield {"type": "token", "data": result["answer"]}
            return
        events = service.ask_stream(
            session_id=request.session_id,
            question=request.question,
            mode=request.mode,
            prompt_id=request.prompt_id,
            persona_type=request.persona_type,
            user_prompt=user_prompt,
            rag_rules=rag_rules,
            threeway_rules=threeway_rules,
            restore_memory=request.restore_memory,
            effective_machine_code=effective_machine_code,
        )
        async with aclosing(events) as stream:
            async for event in stream:
                yield event

    if request.background:
        return answer_jobs.start(int(request.session_id), request.question, request.mode,
                                 request.persona_type, request.retry_message_id, answer_events)

    async def event_generator(events, first_event=None):
        # The legacy plain-text response cannot replace bytes already sent.
        buffered = [] if request.mode == "rag" else None
        async with aclosing(events):
            event = first_event if first_event is not None else await anext(events, None)
            while event is not None:
                if event["type"] == "metadata":
                    yield f"METADATA:{json.dumps(event['data'])}\n\n"
                elif buffered is not None and event["type"] in ("token", "replace"):
                    if event["type"] == "replace":
                        buffered.clear()
                    buffered.append(event["data"])
                elif event["type"] == "token":
                    yield event["data"]
                try:
                    event = await anext(events, None)
                except RepeatedAnswerError as exc:
                    yield str(exc)
                    return
            if buffered is not None:
                yield "".join(buffered)

    if request.mode == "electrical":
        from app.core.electrical_qa import electrical_response
        content = electrical_response(client_request, answer_events())
    else:
        events = answer_events()
        first = None
        if request.mode == THREEWAY_V2_MODE:
            # Keep retrieval errors as HTTP responses before streaming starts.
            first = await run_until_disconnect(client_request, anext(events))
            if first is None:
                await events.aclose()
                return Response(status_code=204)
        content = event_generator(events, first)

    return StreamingResponse(
        content,
        media_type="text/event-stream; charset=utf-8",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        }
    )

@app.get("/configs")
def list_configs():
    return {
        key: {
            "id":         cfg.id,
            "provider":   cfg.llm.provider,
            "model_name": cfg.llm.model_name,
        }
        for key, cfg in CONFIGS.items()
    }

app.include_router(promptRouter)
app.include_router(historyRouter)
app.include_router(dailyReportRouter)
app.include_router(documentRouter)
app.include_router(figureRouter)
app.include_router(alarmRouter)
app.include_router(cmsRouter)
app.include_router(mesRouter)
app.include_router(voiceRouter)
app.include_router(ladderRouter)
app.include_router(knowledgeGraphRouter)

if __name__ == "__main__":
    # 스레드 풀 초기화
    initialize_thread_pools()

    try:
        database.get_db_connection()
        uvicorn.run(app, host="0.0.0.0", port=8000)
    finally:
        # 애플리케이션 종료 시 스레드 풀 정리
        get_db_thread_pool().shutdown()
        get_api_thread_pool().shutdown()
