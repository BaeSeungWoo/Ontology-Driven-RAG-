import type { LlmModel, LlmMode } from "@/constants/llmOptions";
import type { PersonaType } from "@/constants/personaOptions";
import type { LadderDiagram } from "@/types/ladder";

export type ChatRole = "user" | "assistant";
export type ThreewayBranch = "I" | "V" | "M" | "D";

export type ChatChunk = {
  index: number;
  retrieval_rank?: number;
  threeway_branch?: ThreewayBranch;
  document: string;
  metadata: Record<string, unknown> & { ladder_diagram?: LadderDiagram; source_pdf_path?: string; page_verified?: boolean };
  distance: number | null;
  similarity?: number | null;
  bm25_score?: number | null;
  rrf_score?: number | null;
  vector_rank?: number | null;
  bm25_rank?: number | null;
};

export type ChatMetadata = Record<string, unknown> & {
  scope_blocked?: boolean;
  document_open_request?: boolean;
  document_choices?: DocumentChoice[];
  ui_action?: { type: "open_document"; document: ResolvedDocument };
  threeway_phase?: "loading_index" | "answering";
  threeway_i_relations?: {
    subject: string;
    predicate: string;
    predicate_ko?: string;
    object: string;
    chunk_indices: number[];
  }[];
  progress_history?: { message: string; detail?: string; at: number; stage?: string; elapsed_ms?: number }[];
  progress_started_at?: number;
  progress_updated_at?: number;
  progress_finished_at?: number;
  progress_message?: string;
  elapsed_ms?: number;
  prompt_name?: string;
  images?: string[];
  tables?: string[];
  chunks?: ChatChunk[];
  used_chunks?: ChatChunk[];
  controller_descriptions?: Record<string, string>;
};

export type ResolvedDocument = {
  document_name: string;
  asset_url: string;
  page: number | null;
};

export type DocumentChoice = {
  name: string;
  page: number;
  excerpt: string;
  description?: string;
  document?: ResolvedDocument;
};

export type CreateSessionPayload = {
  prompt_no?: number;
  machine_code?: string;
  questioner: string;
  title: string;
  llm_model: string;
  llm_mode: string;
  llm_persona: PersonaType;
};

export type CreateSessionResponse = {
  result: string;
  session_id: number;
};

export type MessageFeedback = "도움됨" | "틀림" | "부분도움";

export type MessageItem = {
  machine_code?: string;
  message_id: number;
  session_id: number;
  role: ChatRole;
  content: string;
  created_at: string;
  questioner?: string | null;
  model?: string | null;
  llm_mode?: string | null;
  prompt_name?: string | null;
  metadata?: ChatMetadata;
  feedback?: MessageFeedback | null;
  reason?: string | null;
};
