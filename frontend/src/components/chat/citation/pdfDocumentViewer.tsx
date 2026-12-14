"use client";

import { useEffect, useRef, useState } from "react";
import type { ResolvedDocument } from "@/types/chatApi";
import { findHighlightItemIndexes } from "./pdfHighlightMatcher";
import styles from "./citation.module.css";

export type PdfDocumentViewerProps = {
  document: ResolvedDocument;
  pageLabel: string | null;
  pageVerified?: boolean;
  chunkText: string;
  referenceLabel: string;
  onClose?: () => void;
  variant?: "modal" | "panel" | "embedded";
  fitWidth?: boolean;
  isUpdating?: boolean;
  answerEvidenceText?: string;
};

type HighlightRect = {
  left: number;
  top: number;
  width: number;
  height: number;
};

type TextItemLike = {
  str?: string;
  transform?: number[];
  width?: number;
  height?: number;
};

type PdfJsModule = {
  Util: {
    transform: (left: number[], right: number[]) => number[];
  };
  GlobalWorkerOptions: {
    workerSrc: string;
  };
  getDocument: (options: { url: string }) => {
    promise: Promise<PdfDocumentLike>;
    destroy?: () => Promise<void>;
  };
};

type PdfDocumentLike = {
  numPages: number;
  getPage: (pageNumber: number) => Promise<PdfPageLike>;
  destroy?: () => Promise<void>;
};

type PdfPageLike = {
  getViewport: (options: { scale: number }) => PdfViewportLike;
  render: (options: { canvasContext: CanvasRenderingContext2D; viewport: PdfViewportLike }) => {
    cancel: () => void;
    promise: Promise<unknown>;
  };
  getTextContent: () => Promise<{ items: TextItemLike[] }>;
};

type PdfViewportLike = {
  width: number;
  height: number;
  scale: number;
  transform: number[];
};

function getPdfUrl(assetUrl: string) {
  return assetUrl.split("#")[0];
}

function getPageNumber(document: ResolvedDocument) {
  return document.page && document.page > 0 ? document.page : 1;
}

function toHighlightRect(
  pdfjs: Pick<PdfJsModule, "Util">,
  viewport: PdfViewportLike,
  item: TextItemLike
): HighlightRect | null {
  if (!item.transform || item.transform.length < 6) return null;

  const transform = pdfjs.Util.transform(viewport.transform, item.transform);
  const fontHeight = Math.hypot(transform[2], transform[3]);
  const width = Math.max((item.width || 0) * viewport.scale, 2);
  const height = Math.max(fontHeight, (item.height || 0) * viewport.scale, 8);

  return {
    left: transform[4],
    top: transform[5] - height,
    width,
    height,
  };
}

export default function PdfDocumentViewer({
  document,
  pageLabel,
  pageVerified,
  chunkText,
  referenceLabel,
  onClose,
  variant = "modal",
  fitWidth = false,
  isUpdating = false,
  answerEvidenceText,
}: PdfDocumentViewerProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [pageSize, setPageSize] = useState({ width: 0, height: 0 });
  const [highlightRects, setHighlightRects] = useState<HighlightRect[]>([]);
  const hasAnswerContext = answerEvidenceText !== undefined;
  const showLoading = isLoading || isUpdating;
  const pdfUrl = getPdfUrl(document.asset_url);
  const requestedPage = getPageNumber(document);

  useEffect(() => {
    let isMounted = true;
    let renderTask: { cancel: () => void; promise: Promise<unknown> } | null = null;
    let loadedPdf: PdfDocumentLike | null = null;
    let loadingTask: ReturnType<PdfJsModule["getDocument"]> | null = null;

    async function renderPage() {
      setIsLoading(true);
      setLoadError(null);
      setHighlightRects([]);

      try {
        const pdfjs = (await import("pdfjs-dist/build/pdf.mjs")) as unknown as PdfJsModule;
        pdfjs.GlobalWorkerOptions.workerSrc = new URL(
          "pdfjs-dist/build/pdf.worker.mjs",
          import.meta.url
        ).toString();

        loadingTask = pdfjs.getDocument({
          url: pdfUrl,
        });
        const pdf = await loadingTask.promise;
        loadedPdf = pdf;
        if (!isMounted) { await pdf.destroy?.(); return; }
        const pageNumber = Math.min(requestedPage, pdf.numPages);
        const page = await pdf.getPage(pageNumber);
        const viewport = page.getViewport({ scale: 1.35 });
        const canvas = canvasRef.current;
        if (!canvas || !isMounted) return;

        const context = canvas.getContext("2d");
        if (!context) throw new Error("Canvas context is not available.");

        const pixelRatio = window.devicePixelRatio || 1;
        canvas.width = Math.floor(viewport.width * pixelRatio);
        canvas.height = Math.floor(viewport.height * pixelRatio);
        canvas.style.width = fitWidth ? "100%" : `${viewport.width}px`;
        canvas.style.height = fitWidth ? "auto" : `${viewport.height}px`;
        context.setTransform(pixelRatio, 0, 0, pixelRatio, 0, 0);

        setPageSize({ width: viewport.width, height: viewport.height });

        renderTask = page.render({ canvasContext: context, viewport });
        await renderTask.promise;

        // Electrical drawings are shown without automatic location highlights.
        if (hasAnswerContext || pageVerified === false) return;

        const textContent = await page.getTextContent();
        const textItems = textContent.items as TextItemLike[];
        const matchedIndexes = new Set(findHighlightItemIndexes(textItems, chunkText));
        const rects = textItems
          .map((item, index) => (matchedIndexes.has(index) ? toHighlightRect(pdfjs, viewport, item) : null))
          .filter((rect): rect is HighlightRect => rect !== null);

        if (!isMounted) return;
        setHighlightRects(rects);
      } catch (error) {
        if (!isMounted) return;
        if (error instanceof Error && error.name === "RenderingCancelledException") return;
        console.error("PDF.js render failed", error);
        setLoadError("PDF 페이지를 불러오지 못해 기본 뷰어로 표시합니다.");
      } finally {
        if (isMounted) setIsLoading(false);
      }
    }

    renderPage();

    return () => {
      isMounted = false;
      renderTask?.cancel();
      if (typeof loadingTask?.destroy === "function") {
        void loadingTask.destroy().catch(() => {});
      } else if (typeof loadedPdf?.destroy === "function") {
        void loadedPdf.destroy().catch(() => {});
      }
    };
  }, [chunkText, pdfUrl, requestedPage, pageVerified, hasAnswerContext, fitWidth]);

  const content = (
    <div
      className={`${styles.pdfModalDialog} ${
        variant !== "modal" ? styles.pdfPanelDialog : ""
      }`}
      onClick={(event) => event.stopPropagation()}
    >
      <div className={styles.pdfModalHeader}>
        <div className={styles.pdfModalTitleBlock}>
          <strong>{document.document_name}</strong>
          <span>{pageLabel ?? "페이지 정보 없음"}</span>
          {pageVerified === false && <span>색인에 기록된 페이지입니다. 근거 원문의 위치는 확인되지 않았습니다.</span>}
        </div>
        <div className={styles.pdfModalActions}>
          <a
            className={styles.pdfModalIconButton}
            href={document.asset_url}
            target="_blank"
            rel="noreferrer"
            aria-label="새 탭에서 열기"
            title="새 탭에서 열기"
          >
            <span aria-hidden="true">↗</span>
          </a>
          {variant !== "embedded" && onClose && <button
            type="button"
            className={styles.pdfModalIconButton}
            onClick={onClose}
            aria-label="닫기"
            title="닫기"
          >
            <span aria-hidden="true">×</span>
          </button>}
        </div>
      </div>

      <div className={styles.pdfViewerStage} style={hasAnswerContext ? { justifyContent: "flex-start" } : undefined}>
        {showLoading ? (
          <div className={styles.pdfViewerLoadingShade} role="status" aria-live="polite">
            <span className={styles.pdfViewerSpinner} aria-hidden="true" />
            <span>{isUpdating ? "선택한 참조 문서를 불러오는 중입니다." : "PDF 페이지를 불러오는 중입니다."}</span>
          </div>
        ) : null}
        {loadError ? <div className={styles.pdfViewerStatus}>{loadError}</div> : null}
        {loadError ? (
          <iframe
            className={styles.pdfFallbackFrame}
            src={document.asset_url}
            title={document.document_name}
          />
        ) : (
          <div
            className={styles.pdfCanvasWrap}
            style={{ width: pageSize.width || undefined, height: fitWidth ? "auto" : pageSize.height || undefined,
              maxWidth: fitWidth ? "100%" : undefined,
              ...(hasAnswerContext ? { flexShrink: 0, marginInline: "auto" } : {}) }}
          >
            <canvas ref={canvasRef} className={styles.pdfCanvas} />
            <div className={styles.pdfHighlightLayer} aria-hidden="true">
              {highlightRects.map((rect, index) => (
                <span
                  key={`${rect.left}-${rect.top}-${index}`}
                  className={styles.pdfHighlightMark}
                  style={{
                    left: fitWidth ? `${100 * rect.left / pageSize.width}%` : rect.left,
                    top: fitWidth ? `${100 * rect.top / pageSize.height}%` : rect.top,
                    width: fitWidth ? `${100 * rect.width / pageSize.width}%` : rect.width,
                    height: fitWidth ? `${100 * rect.height / pageSize.height}%` : rect.height,
                  }}
                />
              ))}
            </div>
          </div>
        )}
      </div>

      <div className={styles.pdfChunkHighlight}>
        {hasAnswerContext ? <details>
          <summary className={styles.pdfChunkHighlightHeader} style={{ cursor: "pointer", marginBottom: 0 }}>
            <span>{referenceLabel}</span><strong>답변에 연결된 설명</strong>
          </summary>
          <p>{answerEvidenceText || "이 페이지에 직접 연결된 답변 설명이 없습니다."}</p>
          {chunkText && <details><summary>원문 판독 보기</summary><p>{chunkText}</p></details>}
        </details> : <>
        <div className={styles.pdfChunkHighlightHeader}>
          <span>{referenceLabel}</span>
          <strong>{highlightRects.length > 0 ? "PDF 형광펜 적용" : "선택 청크"}</strong>
        </div>
        <p>{chunkText}</p>
        </>}
      </div>
    </div>
  );

  if (variant !== "modal") {
    return content;
  }

  return (
    <div
      className={styles.pdfModalOverlay}
      role="dialog"
      aria-modal="true"
      aria-label="참고문서"
      onClick={onClose}
    >
      {content}
    </div>
  );
}
