from fastapi import APIRouter
from datetime import date
from pydantic import BaseModel, Field

dailyReportRouter = APIRouter(prefix="/api/dailyReport", tags=["dailyReport"])

class ReportSectionsRequest(BaseModel):
    date: date
    reportId: str = Field(min_length=1) #현재는 "OBI" 로 들어와서 string, 추후 reportId가 number형식이면 수정 고려
    locale: str = Field(min_length=2, max_length=10)  # 예: ko_KR

# ==============================
#   공통 유틸 함수
# ==============================
def to_int(value, default=0):
    try:
        return int(float(str(value).replace(",", "").strip()))
    except (TypeError, ValueError):
        return default

def to_float(value, default=0.0):
    try:
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return default

def to_str(value, default=""):
    if value is None:
        return default
    return str(value).strip()

# ==============================
#   00_ 통합 호출
# ==============================
@dailyReportRouter.post("/getReportSections")
def getReportSections(req: ReportSectionsRequest):
    return {}

# ==============================
#   01_ 전일 종합 요약
# ==============================
def _build_summary_section(report: dict):
    """
    01 섹션(전일 종합 요약) 응답 생성.
    """

    # TODO: report 전체 원본을 컨텍스트로 LLM 요약 결과를 text/figures에 반영

    return {
        "text": "",
        "figures": [
            {"name": "", "value": 0},
            {"name": "", "value": 0},
            {"name": "", "value": 0},
        ],
    }

# ==============================
#   02_ 이상 징후 및 경고 / 금일 우선 Action Items
# ==============================
def _build_anomaly_action_section(report: dict, pastReport: dict):
    """
    02 섹션(이상 징후/액션) 응답 생성.
    LLM이 평균/과거 데이터와 현재 report 비교를 통해 문제점과 즉시조치사항을 한다.
    """
    
    # TODO: 현재 report와 이전 평균/과거 데이터(pastReport) 비교 후 
    # LLM으로 이상 징후 및 경고(anomaly) / 당일 조치사항 (action) 을 얻어오는 로직 필요

    return {
        "anomaly": [
            string,
            string,
            ...
        ],
        "action": [
            string,
            string,
            ...
        ],
    }

# ==============================
#   04_ 원인 분석 / 추천 조치
# ==============================
def _build_analysis_section(report: dict):
    """
    04 섹션(원인 분석/조치 제안) 응답 생성.
    report 데이터와 과거(혹은 평균) 데이터를 비교하여 LLM에게 문제점과 발생원인, 원인종합요약, 추천조치를 얻어온다.
    """

    # TODO: 이전 평균 데이터(또는 과거n일) 와 비교 후 
    # LLM으로 각 problem과 그 원인인 cause들, 이에 대한 요약과 추천조치를 얻어오는 로직 필요
    
    return [
        {
            "problem": {
                "cause": [],
                "result": {
                    "summary": "",
                    "action": "",
                },
            },
        },
        {
            "problem": {
                "cause": [],
                "result": {
                    "summary": "",
                    "action": "",
                },
            },
        },
        ...
    ]
