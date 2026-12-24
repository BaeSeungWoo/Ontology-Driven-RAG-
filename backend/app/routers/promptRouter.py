from pathlib import Path

from pydantic import BaseModel
from fastapi import APIRouter, Depends, HTTPException, Request

from app.database import database
from app.core.prompt_manager import PromptManager
from app.core.threeway_prompts import default_threeway_rules, validate_threeway_rules
from app.factories.config import get_factory_config
from app.factories.machines import PROMPT_FACTORIES, factory_options, load_machine_info, request_factory
from app.core.machine_readiness import machine_readiness
from app.core.threeway_v2 import supports_threeway
from pipeline.ingestion.machine_resolver import machine_documents
from app.security.validate_code import session_machine_code

promptRouter = APIRouter(prefix="/api/prompts", tags=["prompts"])




def _machine_list_item(code, info, factory_id):
    documents = set(machine_documents(info, "manual")) | set(machine_documents(info, "controller"))
    return {
        "machine_code": code,
        "machine_name": info["machine_name"],
        "machine_controller": info.get("machine_controller", ""),
        "machine_ver": info.get("machine_ver", ""),
        "has_documents": bool(machine_documents(info)),
        "readiness": "unchecked",
        "searchable_document_count": 0,
        "document_count": len(documents),
        "has_ladder": bool(machine_documents(info, "ladder")),
        "has_electrical": bool(machine_documents(info, "electrical")),
        "has_threeway": supports_threeway(factory_id, code, info),
        "can_select": True,
    }


@promptRouter.get("/factories")
def get_factories():
    return factory_options()


@promptRouter.get("/machines")
def get_machines(client_request: Request, llm_model: str = "vllm_config"):
    machines = load_machine_info(client_request)
    return [_machine_list_item(code, info, request_factory(client_request)) for code, info in machines.items()]


@promptRouter.get("/machines/{machine_code}/readiness")
def get_machine_readiness(machine_code: str, client_request: Request, llm_model: str = "vllm_config"):
    machines = load_machine_info(client_request)
    if machine_code not in machines:
        raise HTTPException(404, detail={"message": "등록되지 않은 장비코드입니다.", "machine_code": machine_code})
    info = machines[machine_code]
    result = _machine_list_item(machine_code, info, request_factory(client_request))
    if not machine_documents(info):
        state = {"readiness": "no_documents", "searchable_document_count": 0,
                 "document_count": 0, "has_ladder": False, "has_electrical": False}
    else:
        config = get_factory_config(llm_model, request_factory(client_request))
        state = machine_readiness(config, {machine_code: info})[machine_code]
    result.update(state)
    result["can_select"] = (state["readiness"] in ("ready", "partial") or state["has_electrical"]
                            or result["has_threeway"])
    if result["can_select"]:
        return result
    message = ("선택한 장비에 매뉴얼이 등록되지 않았습니다." if state["readiness"] == "no_documents"
               else "선택한 장비의 검색 데이터를 확인할 수 없습니다. 검색 DB를 확인해 주세요."
               if state["readiness"] == "check_failed" else "선택한 장비의 매뉴얼 검색 데이터가 없습니다.")
    raise HTTPException(409, detail={"message": message, "machine": result})


@promptRouter.post("/getPromptList")
def getPromptList(client_request: Request, machine_code: str | None = None):
    machine_info = load_machine_info(client_request)

    selected_code = session_machine_code(machine_code, machine_info) if machine_code else None
    try:
        prompt_list = database.getPromptList() if request_factory(client_request) in PROMPT_FACTORIES else []
        json_data = []

        for row in prompt_list:
            json_data.append(
                {
                    "PROMPT_NO": row[0],
                    "PROMPT_NAME": row[1],
                    "PROMPT_TXT": row[2],
                    "CREATE_USER": row[3],
                    "SEL_YN": "N",
                }
            )

        return {
            "rows": json_data,
            "machine_code": selected_code,
            "machine_info": machine_info.get(selected_code),
        }
    except Exception as e:
        print(f"get_prompt_list error: {e}")
        raise HTTPException(
            status_code=500,
            detail="프롬프트 목록 조회 중 오류가 발생했습니다.",
        )


def require_prompt_factory(request: Request):
    if request_factory(request) not in PROMPT_FACTORIES:
        raise HTTPException(403, "공용 프롬프트는 연암·풍산·율곡에서 사용할 수 있습니다.")


rag_prompt_router = APIRouter(prefix="/rag", dependencies=[Depends(require_prompt_factory)])
threeway_prompt_router = APIRouter(prefix="/threeway", dependencies=[Depends(require_prompt_factory)])


def default_rag_rules():
    path = Path(__file__).resolve().parents[2] / "prompts" / "registry.json"
    return PromptManager(str(path)).rag_defaults()


@rag_prompt_router.get("/default")
def rag_default():
    return default_rag_rules()


@threeway_prompt_router.get("/default")
def threeway_default():
    return default_threeway_rules()


class RagPreset(BaseModel):
    name: str
    rules: dict[str, str]
    author: str
    prompt_no: int | None = None


def _save_preset(preset: RagPreset, *, threeway: bool):
    name = preset.name.strip()
    if not name or not any(value.strip() for value in preset.rules.values()):
        raise HTTPException(422, "이름과 지시문을 입력해 주세요.")
    if not threeway and preset.rules.keys() != default_rag_rules().keys():
        raise HTTPException(422, "기본 지시문이 변경되었습니다. 설정을 다시 열어 주세요.")
    try:
        rules = validate_threeway_rules(preset.rules) if threeway else preset.rules
        number = database.save_rag_prompt(name, rules, preset.author.strip(), preset.prompt_no, threeway=threeway)
    except database.PromptConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except UnicodeEncodeError as exc:
        raise HTTPException(422, "이름에 DB에서 지원하지 않는 문자가 있습니다.") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"prompt_no": number}


@rag_prompt_router.post("")
def save_rag_preset(preset: RagPreset):
    return _save_preset(preset, threeway=False)


@threeway_prompt_router.post("")
def save_threeway_preset(preset: RagPreset):
    return _save_preset(preset, threeway=True)


@rag_prompt_router.delete("/{prompt_no}", status_code=204)
def delete_rag_preset(prompt_no: int):
    if not database.delete_rag_prompt(prompt_no):
        raise HTTPException(404, "이미 삭제되었거나 존재하지 않는 저장본입니다.")


@threeway_prompt_router.delete("/{prompt_no}", status_code=204)
def delete_threeway_preset(prompt_no: int):
    if not database.delete_rag_prompt(prompt_no, threeway=True):
        raise HTTPException(404, "이미 삭제되었거나 존재하지 않는 저장본입니다.")


promptRouter.include_router(rag_prompt_router)
promptRouter.include_router(threeway_prompt_router)
