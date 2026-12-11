import { useState } from "react";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import AssistantMessageBubble from "@/components/chat/answer/assistantMessageBubble";
import Citation from "@/components/chat/citation/citation";
import type { SelectedCitation } from "@/components/chat/citation/citationUtils";
import type { ChatChunk, MessageItem, ThreewayBranch } from "@/types/chatApi";

const openPdf = vi.hoisted(() => vi.fn());
vi.mock("@/components/chat/figureExplanationProvider", () => ({
  usePdfDocument: () => openPdf,
  useLadderAnalysis: () => ({}),
  useFigureExplanation: () => undefined,
}));

function chunk(index: number, branch?: ThreewayBranch): ChatChunk {
  return { index, threeway_branch: branch, retrieval_rank: index, distance: null, document: `근거 원문 ${index}`,
    metadata: { source_kind: "threeway", source_doc_name: `Manual-${index}.pdf`, page_range: String(index + 10) } };
}

const chunks = Array.from({ length: 20 }, (_, i) => chunk(i + 1, i < 10 ? "I" : i < 15 ? "V" : "M"));
const answer: MessageItem = {
  message_id: 3, session_id: 1, role: "assistant", llm_mode: "3wayVer2", created_at: "",
  content: "사양 [chunk:5], 점검 [chunk:2], 운전 [chunk:12]. [chunk:5] [chunk:99]",
  metadata: { chunks },
};

function AnswerWithEvidence({ message = answer }: { message?: MessageItem }) {
  const [selected, setSelected] = useState<SelectedCitation>(null);
  const select = (messageId: string, chunkIndex: number) => setSelected({ messageId, chunkIndex });
  return <>
    <AssistantMessageBubble message={{ id: String(message.message_id), role: "assistant", text: message.content,
      createdAt: 0, llmMode: message.llm_mode === "rag" ? "rag" : "3wayVer2", metadata: message.metadata }}
      onCitationSelect={select} selectedCitationChunkIndex={selected?.chunkIndex} />
    <Citation messages={[message]} isCollapsed={false} onToggle={() => {}} selectedCitation={selected}
      onCitationSelect={select} onDocumentOpen={openPdf} />
  </>;
}

afterEach(() => { cleanup(); openPdf.mockReset(); });

it("matches the three numbered citations to cards and groups the other seventeen by retrieval path", async () => {
  render(<AnswerWithEvidence />);
  expect(screen.getByRole("heading", { name: "답변에서 인용한 근거 3개" })).toBeDefined();
  expect(screen.getByRole("heading", { name: "참고 근거 17개" })).toBeDefined();
  for (const label of ["I · 그래프 문단·표 8개", "V · 텍스트 벡터 검색 4개", "M · 이미지로 찾은 페이지 근거 5개"]) {
    expect(screen.getByText(label).closest("details")?.open).toBe(false);
  }
  const links = screen.getAllByRole("link", { name: /참조/ });
  expect(links.map(link => [link.textContent, link.getAttribute("href")])).toEqual([
    ["1", "#chunk-5"], ["2", "#chunk-2"], ["3", "#chunk-12"],
  ]);
  fireEvent.click(links[2]);
  const citedCard = screen.getByRole("button", { name: /V · 텍스트 벡터 검색.*Manual-12.pdf/ }).closest("article")!;
  expect(within(citedCard).getByTitle("텍스트 벡터 검색").textContent).toBe("V");
  expect(within(citedCard).getByText("근거 원문 12")).toBeDefined();
  fireEvent.click(within(citedCard).getByRole("button", { name: "참고문서 열기" }));
  expect(openPdf).toHaveBeenCalledWith(expect.objectContaining({
    referenceLabel: "참조3", sourceDocName: "Manual-12.pdf", pageRange: "22",
  }));

  fireEvent.click(screen.getByText("M · 이미지로 찾은 페이지 근거 5개"));
  fireEvent.click(screen.getByRole("button", { name: /Manual-20.pdf/ }));
  const referenceCard = screen.getByText("근거 원문 20").closest("article")!;
  expect(within(referenceCard).getByTitle("이미지로 찾은 페이지 근거").textContent).toBe("M");
  fireEvent.click(await within(referenceCard).findByRole("button", { name: "참고문서 열기" }));
  expect(openPdf).toHaveBeenLastCalledWith(expect.objectContaining({
    referenceLabel: "참고 근거", sourceDocName: "Manual-20.pdf", pageRange: "30",
  }));
});

it("uses the same citation number and PDF target after loading a saved answer again", () => {
  const saved = JSON.stringify(answer);
  const view = render(<AnswerWithEvidence />);
  view.unmount();
  render(<AnswerWithEvidence message={JSON.parse(saved)} />);
  fireEvent.click(screen.getByRole("link", { name: "참조 2" }));
  fireEvent.click(screen.getByRole("button", { name: "참고문서 열기" }));
  expect(openPdf).toHaveBeenCalledWith(expect.objectContaining({
    referenceLabel: "참조2", sourceDocName: "Manual-2.pdf", pageRange: "12", chunkText: "근거 원문 2",
  }));
});

it("restores markerless history with zero citations and preserves optional or unrecorded retrieval paths", () => {
  const saved = JSON.parse(JSON.stringify({ ...answer, content: "이전 답변", metadata: {
    chunks: [chunk(1, "D"), chunk(2)], used_chunks: [chunk(1, "D")],
  } }));
  render(<AnswerWithEvidence message={saved} />);
  expect(screen.getByRole("heading", { name: "답변에서 인용한 근거 0개" })).toBeDefined();
  expect(screen.getByRole("heading", { name: "참고 근거 2개" })).toBeDefined();
  expect(screen.getByLabelText("인용 청크 0개")).toBeDefined();
  expect(screen.queryByRole("link", { name: /참조/ })).toBeNull();
  expect(screen.getByText("D · 부품·항목 번호 추가 검색 1개")).toBeDefined();
  expect(screen.getByText("경로 미기록 1개")).toBeDefined();
});

it("keeps ordinary RAG citations and direct PDF choices on their existing paths", () => {
  const { rerender } = render(<AnswerWithEvidence message={{ ...answer, llm_mode: "rag", content: "설명 [chunk:1]",
    metadata: { chunks: [{ ...chunk(1), metadata: { source_kind: "manual", source_doc_name: "Manual-1.pdf" } }] } }} />);
  expect(screen.getByRole("link", { name: "참조 1" })).toBeDefined();
  expect(screen.queryByRole("heading", { name: /답변에서 인용한 근거/ })).toBeNull();

  const document = { document_name: "Manual.pdf", asset_url: "/assets/Manual.pdf#page=4", page: 4 };
  rerender(<AnswerWithEvidence message={{ ...answer, content: "PDF를 선택하세요.", metadata: {
    document_open_request: true, document_choices: [{ name: document.document_name, excerpt: "", page: 4, document }],
  } }} />);
  fireEvent.click(screen.getByRole("button", { name: /Manual.pdf/ }));
  expect(openPdf).toHaveBeenCalledWith(expect.objectContaining({ pageRange: "4" }), document);
  expect(screen.queryByRole("heading", { name: /답변에서 인용한 근거/ })).toBeNull();
});
