/**
 * 기능: 채팅 설정에서 사용하는 LLM 모델/모드 옵션과 타입을 정의한다.
 * 목적: 화면 선택값과 API 전송값의 계약을 한 곳에서 일관되게 관리한다.
 * In: 모델/모드 value-label 쌍 목록
 * Out: LlmModel, LlmMode, LLM_MODEL_OPTIONS, LLM_MODE_OPTIONS
 */

import type { FactoryId } from "@/services/api";

export type LlmModel = "ollama_config" | "vllm_config" | "openai_config" | "anthropic_config" | "google_config";
// export type LlmMode = "base" | "rag" | "graph";
export type LlmMode = "base" | "rag" | "3wayVer2" | "graph" | "chroma" | "faiss" | "kg" | "ladder" | "multimodal" | "judge" | "cms" | "paddleocr" | "repairHistory" | "electrical";

export type LlmModelOption = {
  value: LlmModel;
  label: string;
};

export type LlmModeOption = {
  value: LlmMode;
  label: string;
};

export function isOperatorRagMode(factory: FactoryId, mode: LlmMode) {
  return mode === "rag" || (mode === "repairHistory" && ["yunam_origin", "yunam", "yulkok", "poongsan"].includes(factory));
}

export function supportsThreeway(factory: FactoryId, machineCode?: string) {
  return factory === "yunam" && machineCode === "M005";
}

export function isThreewayMode(mode: string) {
  return mode === "3wayVer2";
}

export function restoreLlmMode(mode: string) {
  if (mode === "3wayMerge") return "3wayVer2";
  if (mode === "maintenance") return "repairHistory";
  return mode;
}

export const LLM_MODEL_OPTIONS: LlmModelOption[] = [
  { value: "ollama_config", label: "Ollama" },
  { value: "vllm_config", label: "vLLM" },
  { value: "openai_config", label: "OpenAI" },
  { value: "anthropic_config", label: "Anthropic" },
  { value: "google_config", label: "Gemini" },
];

export const LLM_MODE_OPTIONS: LlmModeOption[] = [
  { value: "base", label: "Base" },
  { value: "rag", label: "RAG" },
  { value: "3wayVer2", label: "3way Ver2" },
  { value: "repairHistory", label: "RAG + 수리 사례" },
  // { value: "paddleocr", label: "OCR 비교 · 새 OCR" },
  // { value: "graph", label: "Graph" },
  // { value: "chroma", label: "Chroma" },
  // { value: "faiss", label: "FAISS" },
  // { value: "kg", label: "KG" },
  { value: "ladder", label: "Ladder" },
  { value: "cms", label: "CMS" },
  { value: "electrical", label: "전기도면 고장진단 QA" },
  // { value: "multimodal", label: "MultiModal" },
  // { value: "judge", label: "Judge" },
];
