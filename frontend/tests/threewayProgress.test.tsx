import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import ThreewayProgress from "@/components/chat/answer/threewayProgress";

afterEach(cleanup);

const history = [
  { stage: "queue", message: "질문 처리 순서를 기다리는 중", at: 1000, elapsed_ms: 0 },
  { stage: "question_analysis", message: "장비/매뉴얼 확인 중", at: 1100, elapsed_ms: 100 },
  { stage: "document_request", message: "문서 열기 요청인지 확인하는 중", at: 3100, elapsed_ms: 2100 },
  { stage: "worker_queue", message: "3way 검색 순서를 기다리는 중", at: 3400, elapsed_ms: 2400 },
  { stage: "text_search", message: "관련 문장을 검색하는 중", at: 4000, elapsed_ms: 3000 },
];

it("updates the collapsed summary and keeps it open when the user expands it", () => {
  const progress = (count: number) => <ThreewayProgress isGenerating failed={false}
    metadata={{ progress_history: history.slice(0, count) }} />;
  const { rerender } = render(progress(2));
  const panel = screen.getByRole("status").closest("details")!;
  const summary = panel.querySelector("summary")!;
  expect(panel.open).toBe(false);
  expect(summary.textContent).toContain("장비/매뉴얼 확인 중");
  rerender(progress(3));
  expect(summary.textContent).toContain("문서 열기 요청인지 확인하는 중");
  expect(panel.open).toBe(false);

  fireEvent.click(summary);
  rerender(progress(5));
  expect(panel.open).toBe(true);
  expect(summary.textContent).toContain("관련 문장을 검색하는 중");
  const timeline = screen.getByRole("list", { name: "답변 처리 단계" });
  expect(timeline.textContent).toMatch(/질문 처리.*장비\/매뉴얼 확인 중.*문서.*요청.*답변 생성/);
  expect(within(timeline).getByText("2.0초")).toBeDefined();
  const generation = within(timeline).getByRole("list", { name: "답변 생성 세부 단계" });
  expect(within(generation).getAllByRole("listitem")).toHaveLength(2);
  expect(generation.querySelector('[aria-current="step"]')?.textContent).toContain("관련 문장을 검색하는 중");
  fireEvent.click(summary);
  expect(panel.open).toBe(false);
});

it("ends the timeline at the last recorded stage for document requests and interruptions", () => {
  const metadata = { progress_history: history.slice(0, 3), elapsed_ms: 2700 };
  const { rerender } = render(<ThreewayProgress metadata={metadata} isGenerating={false} failed={false} />);
  fireEvent.click(screen.getByText("답변 진행 상황"));
  expect(screen.getByText("총 2.7초")).toBeDefined();
  expect(screen.getAllByRole("listitem")).toHaveLength(3);
  expect(screen.queryByText("답변 생성")).toBeNull();
  rerender(<ThreewayProgress metadata={metadata} isGenerating={false} failed />);
  expect(screen.getByText("중단").closest("li")?.textContent).toContain("문서");
});
