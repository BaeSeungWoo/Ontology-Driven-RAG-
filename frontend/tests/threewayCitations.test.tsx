import { useState } from "react";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterAll, afterEach, beforeAll, expect, it, vi } from "vitest";
import AssistantMessageBubble from "@/components/chat/answer/assistantMessageBubble";
import Citation from "@/components/chat/citation/citation";
import type { SelectedCitation } from "@/components/chat/citation/citationUtils";
import type { ChatChunk, MessageItem, ThreewayBranch } from "@/types/chatApi";

const openPdf = vi.hoisted(() => vi.fn());
const scrollToCard = vi.fn();
const originalScroll = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "scrollIntoView");
beforeAll(() => Object.defineProperty(HTMLElement.prototype, "scrollIntoView", { configurable: true, value: scrollToCard }));
afterAll(() => {
  if (originalScroll) Object.defineProperty(HTMLElement.prototype, "scrollIntoView", originalScroll);
  else Reflect.deleteProperty(HTMLElement.prototype, "scrollIntoView");
});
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

afterEach(() => { cleanup(); openPdf.mockReset(); scrollToCard.mockClear(); });

it("renders mixed parameter formats as ordinary list items without badges", () => {
  const content = [
    "- **Parameter ZMI(No.1006#5)**: 원점 복귀 방향입니다.",
    "- **Parameter ZRN**: 원점 복귀 신호입니다.",
    "- **Parameter No.1423**: Parameter No.1424와 함께 확인합니다. [chunk:2]",
    "주의사항: 설정을 확인하세요.",
  ].join("\n");
  render(<AnswerWithEvidence message={{ ...answer, content }} />);
  const title = screen.getByText("Parameter No.1423", { selector: "strong" });
  expect(title.className).toBe("");
  const items = within(title.closest("ul")!).getAllByRole("listitem");
  expect(items.map(item => item.className)).toEqual(["", "", ""]);
  expect(within(items[2]).getByText(/Parameter No\.1424/)).toBe(items[2]);
  expect(screen.getByRole("link", { name: "참조 1" }).getAttribute("href")).toBe("#chunk-2");
  expect(screen.getByRole("region", { name: "주의사항" })).toBeDefined();
});

function rankedChunk(index: number, branch: ThreewayBranch, documentName: string, rank: number) {
  const item = chunk(index, branch);
  return { ...item, retrieval_rank: rank, metadata: { ...item.metadata, source_doc_name: documentName } };
}

it("shows collapsed cards in first-mention order with visible document names and controller descriptions", () => {
  const hardware = "B-64483EN_02_FS30i31i32i-B Connection(Hardware)";
  const operation = "B-64484KO_05";
  const hardwareDescription = "FANUC Series 30i/31i/32i-MODEL B 결합설명서(HARDWARE)";
  const operationDescription = "FANUC Series 30i/31i/32i-MODEL B 취급설명서(선반/머시닝센터 공통)";
  const manual = "DHF 8000 사용 설명서.pdf";
  const message = { ...answer,
    content: "점검 [chunk:7] [chunk:99], 운전 [chunk:12], 조작 [chunk:4] [chunk:2] [chunk:7].",
    metadata: {
      chunks: [
        rankedChunk(2, "I", operation, 1), { ...rankedChunk(12, "V", manual, 2), similarity: 0.9 },
        rankedChunk(4, "D", operation, 11), rankedChunk(7, "M", hardware, 7),
      ],
      controller_descriptions: {
        [hardware]: `${hardwareDescription} (B-64483EN/02, 영문)`,
        [operation]: `${operationDescription} (B-64484KO/05, 국문)`,
      },
    },
  };
  render(<AnswerWithEvidence message={message} />);
  const list = screen.getByRole("region", { name: "참조 요약" });
  const cards = within(list).getAllByRole("button");
  expect(cards.map(card => within(card).getByText(/^\d+$/).textContent)).toEqual(["1", "2", "3", "4"]);
  const branchLabels = ["M - 멀티모달", "V - 벡터검색", "D - 부품·항목 번호 추가 검색", "I - 지식그래프"];
  expect(cards.map(card => within(card).getByTitle(/^검색 순위 /).textContent))
    .toEqual(["검색 순위 7", "검색 순위 2", "검색 순위 11", "검색 순위 1"]);
  expect(cards.map(card => within(card).getByText(/^p\./).textContent)).toEqual(["p.17", "p.22", "p.14", "p.12"]);
  expect(screen.getAllByRole("link", { name: /참조/ }).map(link => link.getAttribute("href")))
    .toEqual(["#chunk-7", "#chunk-12", "#chunk-4", "#chunk-2"]);
  for (const [index, name] of [hardware, manual, operation, operation].entries()) {
    expect(cards[index].getAttribute("aria-expanded")).toBe("false");
    expect(cards[index].closest("details")).toBeNull();
    const branchLabel = within(cards[index]).getByText((_, node) =>
      node?.tagName === "STRONG" && node.textContent === branchLabels[index]);
    expect(branchLabel.closest(".sr-only")).toBeNull();
    const title = within(cards[index]).getByText(name, { selector: "strong" });
    expect(title.textContent).toBe(name);
    expect(title.closest(".sr-only")).toBeNull();
  }
  expect(within(cards[0]).getByText(hardwareDescription)).toBeDefined();
  expect(cards[0].textContent).not.toContain("(B-64483EN/02, 영문)");
  expect(cards[1].querySelector("small")).toBeNull();
  for (const card of cards.slice(2)) {
    expect(within(card).getByText(operationDescription)).toBeDefined();
    expect(card.textContent).not.toContain("(B-64484KO/05, 국문)");
  }
  fireEvent.click(cards[0]);
  fireEvent.click(screen.getByRole("button", { name: "참고문서 열기" }));
  expect(openPdf).toHaveBeenCalledWith(expect.objectContaining({ sourceDocName: hardware, pageRange: "17" }));
});

it.each([
  ["B-62073E-1_04", "결합설명서(BMI) (B-62073E-1/04, 영문)", "결합설명서(BMI)"],
  ["B-54810J@02", "취급설명서 (B-54810J/02, 일문)", "취급설명서"],
  ["사용설명서", "조작 가이드 (208p, 국문)", "조작 가이드 (208p, 국문)"],
  ["점검 가이드", "정비 절차 (개정판, 영문)", "정비 절차 (개정판, 영문)"],
])("formats the separate controller caption for %s", (name, rawDescription, caption) => {
  render(<AnswerWithEvidence message={{ ...answer, content: "근거 [chunk:1]", metadata: {
    chunks: [rankedChunk(1, "I", name, 1)], controller_descriptions: { [name]: rawDescription },
  } }} />);
  const card = screen.getByText(name, { selector: "strong" }).closest("button")!;
  expect(within(card).getByText(caption)).toBeDefined();
  if (caption !== rawDescription) expect(card.textContent).not.toContain(rawDescription);
});

it("reopens a collapsed card and scrolls back to the same citation after switching tabs", async () => {
  render(<AnswerWithEvidence />);
  const clickMarker = () => fireEvent.click(screen.getByRole("link", { name: "참조 2" }));
  clickMarker();
  const card = () => screen.getByRole("button", { name: /Manual-2.pdf/ });
  expect(card().getAttribute("aria-expanded")).toBe("true");
  fireEvent.click(card());
  expect(card().getAttribute("aria-expanded")).toBe("false");
  scrollToCard.mockClear();
  clickMarker();
  await waitFor(() => {
    expect(card().getAttribute("aria-expanded")).toBe("true");
    expect(scrollToCard.mock.contexts.at(-1)).toBe(card());
  });
  fireEvent.click(screen.getByRole("button", { name: "도면·래더" }));
  expect(screen.queryByText("근거 원문 2")).toBeNull();
  scrollToCard.mockClear();
  clickMarker();
  await waitFor(() => {
    expect(screen.getByRole("button", { name: /문서 근거/ }).getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByText("근거 원문 2")).toBeDefined();
    expect(scrollToCard.mock.contexts.at(-1)).toBe(card());
  });
  fireEvent.click(screen.getByRole("button", { name: "참고문서 열기" }));
  expect(openPdf).toHaveBeenCalledWith(expect.objectContaining({ referenceLabel: "참조2", pageRange: "12" }));
});

it("matches the three numbered citations to cards and groups the other seventeen by retrieval path", async () => {
  render(<AnswerWithEvidence />);
  expect(screen.getByRole("heading", { name: "답변에서 인용한 근거 3개" })).toBeDefined();
  expect(screen.getByRole("heading", { name: "참고 근거 17개" })).toBeDefined();
  for (const label of ["I - 지식그래프 8개", "V - 벡터검색 4개", "M - 멀티모달 5개"]) {
    expect(screen.getByText(label).closest("details")?.open).toBe(false);
  }
  const links = screen.getAllByRole("link", { name: /참조/ });
  expect(links.map(link => [link.textContent, link.getAttribute("href")])).toEqual([
    ["1", "#chunk-5"], ["2", "#chunk-2"], ["3", "#chunk-12"],
  ]);
  fireEvent.click(links[2]);
  const citedCard = screen.getByRole("button", { name: /V - 벡터검색.*Manual-12.pdf/ }).closest("article")!;
  expect(within(citedCard).getByText("V").closest("strong")?.textContent).toBe("V - 벡터검색");
  expect(within(citedCard).getByText("근거 원문 12")).toBeDefined();
  fireEvent.click(within(citedCard).getByRole("button", { name: "참고문서 열기" }));
  expect(openPdf).toHaveBeenCalledWith(expect.objectContaining({
    referenceLabel: "참조3", sourceDocName: "Manual-12.pdf", pageRange: "22",
  }));

  fireEvent.click(screen.getByText("M - 멀티모달 5개"));
  fireEvent.click(screen.getByRole("button", { name: /M - 멀티모달.*Manual-20.pdf/ }));
  const referenceCard = screen.getByText("근거 원문 20").closest("article")!;
  expect(within(referenceCard).getByTitle("멀티모달").textContent).toBe("M");
  fireEvent.click(await within(referenceCard).findByRole("button", { name: "참고문서 열기" }));
  expect(openPdf).toHaveBeenLastCalledWith(expect.objectContaining({
    referenceLabel: "참고 근거", sourceDocName: "Manual-20.pdf", pageRange: "30",
  }));
});

it("restores controller descriptions and the same citation number and PDF target from a saved answer", () => {
  const saved = JSON.stringify({ ...answer, metadata: { ...answer.metadata, controller_descriptions: {
    "Manual-2.pdf": "컨트롤러 파라미터 설명서(머시닝센터)",
  } } });
  const view = render(<AnswerWithEvidence />);
  view.unmount();
  render(<AnswerWithEvidence message={JSON.parse(saved)} />);
  const card = screen.getByRole("button", { name: /Manual-2\.pdf/ });
  expect(card.getAttribute("aria-expanded")).toBe("false");
  expect(within(card).getByText("Manual-2.pdf", { selector: "strong" })).toBeDefined();
  expect(within(card).getByText("컨트롤러 파라미터 설명서(머시닝센터)")).toBeDefined();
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
  expect(screen.getByText("D - 부품·항목 번호 추가 검색 1개")).toBeDefined();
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
