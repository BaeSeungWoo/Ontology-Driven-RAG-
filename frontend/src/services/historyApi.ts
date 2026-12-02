import api, { API_BASE_URL } from "@/services/api";
import type {
  HistoryPaginationPayload,
  HistoryPaginationResponse,
  HistoryQuestionerCount,
  HistoryQuestionerPayload,
  HistoryResponse,
  HistorySearchMode,
  HistorySearchResponse,
} from "@/types/historyApi";
import type { MessageFeedback } from "@/types/chatApi";

const localHosts = ["localhost", "127.0.0.1", "[::1]"];

function localHistoryApi() {
  const configured = URL.canParse(API_BASE_URL) ? new URL(API_BASE_URL) : undefined;
  return configured && localHosts.includes(configured.hostname) ? configured.origin : "http://127.0.0.1:8000";
}

export async function canDeleteHistory(signal: AbortSignal): Promise<boolean> {
  if (!localHosts.includes(window.location.hostname)) return false;
  const response = await api.get<{ can_manage: boolean }>(`${localHistoryApi()}/api/history/management`, { signal });
  return response.data.can_manage;
}

export async function searchHistory(mode: HistorySearchMode, feedback: MessageFeedback | "평가" | null, machineCode: string): Promise<HistorySearchResponse[]> {
  const response = await api.post<HistorySearchResponse[]>("/api/history/search", { mode, feedback, machine_code: machineCode });
  return response.data;
}

export async function getHistory(): Promise<HistoryResponse[]> {
  const response = await api.post<HistoryResponse[]>("/api/history/getHistory", {});
  return response.data;
}

export async function getHistoryPagination(
  payload: HistoryPaginationPayload
): Promise<HistoryPaginationResponse> {
  const response = await api.post<HistoryPaginationResponse>("/api/history/getHistoryPagination", payload);
  return response.data;
}

export async function getHistoryQuestioner(
  payload: HistoryQuestionerPayload
): Promise<HistoryPaginationResponse> {
  const response = await api.post<HistoryPaginationResponse>("/api/history/getHistoryQuestioner", payload);
  return response.data;
}

export async function getHistoryQuestionerCounts(): Promise<HistoryQuestionerCount[]> {
  const response = await api.post<HistoryQuestionerCount[]>("/api/history/getHistoryQuestioner", {});
  return response.data;
}

export async function setHistoryPin(sessionId: number, isPinned: boolean): Promise<void> {
  await api.put(`/api/history/sessions/${sessionId}/pin`, { is_pinned: isPinned });
}

export async function deleteHistorySession(sessionId: number): Promise<void> {
  await api.delete(`${localHistoryApi()}/api/history/sessions/${sessionId}`);
}
