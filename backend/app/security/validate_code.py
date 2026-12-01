from ipaddress import IPv6Address, ip_address
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from app.factories.machines import history_factory_id
from pipeline.ingestion.machine_resolver import machine_documents


def require_machine_documents(code, machines):
    if code != "ALL" and not machine_documents(machines.get(code, {})):
        raise HTTPException(status_code=409, detail="매뉴얼이 등록되지 않아 준비 중인 장비입니다. 채팅을 사용할 수 없습니다.")


def session_machine_code(requested_code, machines):
    code = (requested_code or "").strip() or "ALL"
    if code != "ALL" and code not in machines:
        raise HTTPException(status_code=400, detail="등록되지 않은 장비코드입니다.")
    require_machine_documents(code, machines)
    return code


def cms_machine_code(machine_code, requested_code, machines):
    requested_code = (requested_code or "").strip()
    if machine_code and machine_code != "ALL":
        return machine_code
    if requested_code:
        if requested_code == "ALL" or requested_code not in machines:
            raise HTTPException(status_code=400, detail="등록되지 않은 CMS 장비코드입니다.")
        return requested_code
    return machine_code


def validate_code(factory_id, session_info) -> str:
    if session_info is None:
        raise HTTPException(status_code=404, detail="세션을 찾을 수 없습니다.")
    if session_info.get("factory") != history_factory_id(factory_id):
        raise HTTPException(status_code=403, detail="다른 공장의 대화 이력에는 접근할 수 없습니다.")
    code = (session_info.get("machine_code") or "").strip()
    if not code:
        raise HTTPException(status_code=400, detail="세션 장비코드가 없습니다.")
    return code


def _is_loopback_ip(host: str) -> bool:
    try:
        address = ip_address(host)
    except ValueError:
        return False
    if isinstance(address, IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return address.is_loopback


def is_local_history_admin(request: Request) -> bool:
    # 관리 API는 브라우저가 백엔드에 직접 연결한다. 프록시 경유 요청은 허용하지 않는다.
    if not request.client or not _is_loopback_ip(request.client.host):
        return False
    if any(name == "forwarded" or name.startswith("x-forwarded-") for name in request.headers):
        return False
    try:
        host = request.url.hostname or ""
        origin = request.headers.get("origin")
        origin_host = (urlsplit(origin).hostname or "") if origin is not None else host
    except ValueError:
        return False
    return all(name == "localhost" or _is_loopback_ip(name) for name in (host, origin_host))


def require_local_history_admin(request: Request) -> None:
    if not is_local_history_admin(request):
        raise HTTPException(status_code=403, detail="이력 삭제는 서버 PC에서만 할 수 있습니다.")
