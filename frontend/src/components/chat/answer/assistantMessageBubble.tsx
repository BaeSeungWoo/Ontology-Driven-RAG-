import { Fragment, useState, type ReactNode } from "react";
import type { Element } from "hast";
import { ChevronDown } from "lucide-react";
import Image from "next/image";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import remarkAnswerFormatting from "./remarkAnswerFormatting";
import remarkAnswerCallouts from "./remarkAnswerCallouts";
import rehypeAlarmHighlights from "./rehypeAlarmHighlights";
import rehypeParameterHighlights, { parameterListTitle } from "./rehypeParameterHighlights";
import AnswerCallout, { calloutKind } from "./answerCallout";
import ElectricalProgress from "./electricalProgress";
import ThreewayProgress from "./threewayProgress";

import styles from "./answer.module.css";
import { toCitationDisplayText } from "./citationText";
import { formatCmsDateTime } from "@/utils/formatCmsDateTime";
import type { AnswerMessage } from "@/types/chat";
import LadderDiagrams from "./ladderDiagram";
import AnswerFeedback from "./answerFeedback";
import AssetPanel from "../assetPanel";
import { getCitationDocumentRequest, getLadderChunks, getReferenceItems } from "../citation/citationUtils";
import { SignalButton, signalButtons } from "../ladderAnswer";
import { useLadderAnalysis, usePdfDocument } from "../figureExplanationProvider";

type AssistantMessageBubbleProps = {
  ladderAddresses?: ReadonlySet<string>;
  canExplainFigure?: boolean;
  message: AnswerMessage;
  isActive?: boolean;
  isGenerating?: boolean;
  onStop?: () => void;
  onRetry?: () => void;
  selectedCitationChunkIndex?: number | null;
  onActivate?: (assistantMessageId: string) => void;
  onCitationSelect?: (assistantMessageId: string, chunkIndex: number) => void;
};

function isParameterListItem(node?: Element) {
  // 항목 사이에 빈 줄이 있으면 Markdown이 첫 문장을 p로 감싼다.
  const firstContent = (element?: Element) =>
    element?.children.find(child => child.type !== "text" || child.value.trim());
  const first = firstContent(node);
  const label = first?.type === "element" && first.tagName === "p" ? firstContent(first) : first;
  if (label?.type !== "element" || label.tagName !== "strong" || label.children.length !== 1) return false;

  const title = label.children[0];
  return title.type === "text" && parameterListTitle.test(title.value.trim());
}

export default function AssistantMessageBubble({
  ladderAddresses,
  message,
  isActive = false,
  isGenerating = false,
  onStop,
  onRetry,
  selectedCitationChunkIndex = null,
  onActivate,
  onCitationSelect,
  canExplainFigure = false,
}: AssistantMessageBubbleProps) {
  // =========================
  // state
  // =========================
  const normalizedText = message.text.trim();
  const { openAnswerSignal } = useLadderAnalysis();
  const openPdf = usePdfDocument();
  const [citationOpenError, setCitationOpenError] = useState("");
  // 빈 답변 placeholder와 실제 스트리밍 중 상태를 분리해 spinner 유지 시간을 제어한다.
  const isPlaceholderLoading =
    normalizedText.length === 0 || normalizedText === "(응답 생성 중...)";
  const isThinking = isGenerating;
  const isThreeway = message.llmMode === "3wayVer2";
  const isInterrupted = !isThinking && (isPlaceholderLoading || message.metadata?.request_failed === true);
  const isCompleteThreeway = isThreeway && !isThinking && !isInterrupted;
  const generationId = message.metadata?.generation_id;
  const choices = message.metadata?.document_choices;
  const opened = message.metadata?.opened_document || message.metadata?.ui_action?.type === "open_document";
  const pdfChoices = !isThinking && !isInterrupted && !opened && Array.isArray(choices)
    ? choices.flatMap(({ document, excerpt, page, description }) => document ? [{ document, excerpt, page, description }] : []) : [];
  const pdfGroups = new Map<string, typeof pdfChoices>();
  for (const choice of pdfChoices) {
    const key = choice.document.asset_url.split("#")[0];
    const group = pdfGroups.get(key);
    if (group) group.push(choice);
    else pdfGroups.set(key, [choice]);
  }
  const showPdfChoices = pdfGroups.size > 0;
  const hasPageGroups = Array.from(pdfGroups.values()).some(pages => pages.length > 1);
  const hasDirectChoices = Array.from(pdfGroups.values()).some(pages => pages.length === 1);
  const retryAttempt = message.metadata?.retry_attempt;
  const elapsedMs = message.metadata?.elapsed_ms;
  const elapsedLabel = typeof elapsedMs === "number" && Number.isFinite(elapsedMs) && elapsedMs >= 0
    ? `${(elapsedMs / 1000).toFixed(1)}s`
    : "시간 미기록";
  const citedChunkCount = !isThreeway && message.metadata?.used_chunks
    ? new Set(message.metadata.used_chunks.map((chunk) => chunk.index)).size
    : getReferenceItems(message.text, message.metadata).length;

  // =========================
  // 함수
  // =========================
  /**
   * 기능: 텍스트 내부의 <br> 문자열을 실제 줄바꿈 노드로 치환한다.
   * 목적: Markdown 표 구조를 유지하면서 셀/문단 내부 줄바꿈만 처리한다.
   * In: children(ReactNode)
   * Out: ReactNode[]
   */
  const renderWithBreakTags = (children: ReactNode) => {
    const nodes = Array.isArray(children) ? children : [children];

    return nodes.flatMap((node, nodeIndex) => {
      if (typeof node !== "string") {
        return [<Fragment key={`node-${nodeIndex}`}>{node}</Fragment>];
      }

      const parts = node.split(/<br\s*\/?>/gi);

      return parts.flatMap((part, partIndex) => {
        const key = `text-${nodeIndex}-${partIndex}`;
        if (partIndex === 0) return [<Fragment key={key}>{part}</Fragment>];
        return [
          <br key={`br-${key}`} />,
          <Fragment key={key}>{part}</Fragment>,
        ];
      });
    });
  };

  const handleCitationClick = async (
    event: React.MouseEvent<HTMLAnchorElement>,
    href?: string
  ) => {
    const match = href?.match(/^#chunk-(\d+)$/);
    if (!match) return;
    event.preventDefault();
    event.stopPropagation();
    handleActivate();
    const chunkIndex = Number(match[1]);
    onCitationSelect?.(message.id, chunkIndex);
    if (!isThreeway) return;

    setCitationOpenError("");
    const request = getCitationDocumentRequest(
      { content: message.text, metadata: message.metadata, llm_mode: message.llmMode },
      { messageId: message.id, chunkIndex },
    );
    if (!request) return;
    try {
      await openPdf(request);
    } catch {
      setCitationOpenError(`${request.referenceLabel}의 PDF를 열 수 없습니다. 근거 카드에서 다시 시도해 주세요.`);
    }
  };

  /**
   * 기능: 답변 버블 클릭/키보드 활성 이벤트를 처리한다.
   * 목적: 활성 답변 상태를 사용자가 명시적으로 선택할 수 있게 한다.
   * In: click event 또는 keydown(Enter/Space)
   * Out: onActivate(message.id) 호출
   */
  const handleActivate = () => {
    onActivate?.(message.id);
  };

  /**
   * 기능: 키보드로 답변 버블 활성화를 지원한다.
   * 목적: 마우스 외 입력에서도 활성 답변 선택이 가능하도록 접근성을 보장한다.
   * In: keyboard event
   * Out: Enter/Space 입력 시 onActivate(message.id) 호출
   */
  const handleActivateByKeyboard = (event: React.KeyboardEvent<HTMLDivElement>) => {
    if (event.target !== event.currentTarget) return;
    if (event.key !== "Enter" && event.key !== " ") return;
    event.preventDefault();
    handleActivate();
  };

  return (
    <article className={`${styles.messageItem} ${styles.assistantMessage} ${message.llmMode === "ladder" ? styles.ladderMessage : ""}`}>
      <div className={styles.assistantMetaRow}>
        <span className={styles.assistantBrand}>
          <Image src="/logo3.png" alt="" width={32} height={32} />
          Ontology-RAG
        </span>
        {isThinking ? (
          <span className={styles.assistantGenerationStatus} role="status">
            <span className={styles.assistantThinkingSpinner} aria-hidden="true" />
            {typeof retryAttempt === "number" ? `연결 재시도 중 (${retryAttempt}/2)` : "생성 중"}
          </span>
        ) : isInterrupted ? (
          <span role="status">답변 생성 중단</span>
        ) : (
          <span className={styles.assistantStats}>
            <span aria-label={`응답 시간 ${elapsedLabel}`}>{elapsedLabel}</span>
            <span aria-hidden="true"> · </span>
            <span aria-label={`인용 청크 ${citedChunkCount}개`}>{citedChunkCount} chunks</span>
          </span>
        )}
        {isThinking && onStop && (
          <button type="button" className={styles.retryButton} onClick={onStop}>답변 생성 중단</button>
        )}
        <span
          className={`${styles.messageSelectBadge} ${
            isActive ? styles.messageSelectBadgeActive : ""
          }`}
          aria-hidden="true"
        >
          {isActive ? "선택됨" : "근거 보기"}
        </span>
      </div>
      {isThreeway && (
        <ThreewayProgress
          key={isThinking ? (typeof generationId === "string" ? generationId : "running") : "finished"}
          metadata={isThinking && message.metadata?.request_failed ? undefined : message.metadata}
          isGenerating={isThinking}
          failed={isInterrupted}
        />
      )}
      {(!isThreeway || !isThinking || !isPlaceholderLoading) && <div
        className={`${styles.messageBody} ${showPdfChoices ? "" : styles.messageBodyInteractive} ${
          isActive ? styles.messageBodyActive : ""
        }`}
        onClick={showPdfChoices ? undefined : handleActivate}
        onKeyDown={showPdfChoices ? undefined : handleActivateByKeyboard}
        tabIndex={showPdfChoices ? undefined : 0}
        role={showPdfChoices ? undefined : "button"}
        aria-pressed={showPdfChoices ? undefined : isActive}
        aria-label={showPdfChoices ? undefined : "답변 선택"}
      >
        {message.llmMode === "electrical" && (isThinking || !!message.metadata?.progress_history?.length) && (
          <ElectricalProgress
            key={isThinking ? "running" : isInterrupted ? "failed" : "complete"}
            metadata={message.metadata}
            isGenerating={isThinking}
            failed={isInterrupted}
          />
        )}
        {isPlaceholderLoading && !isThinking ? (
          <p role="alert">답변 생성이 중단되었습니다. 다시 시도해 주세요.</p>
        ) : isPlaceholderLoading && message.llmMode === "electrical" ? null : isPlaceholderLoading ? (
          <div className={styles.assistantLoading} aria-live="polite" aria-atomic="true">
            <p className={styles.loadingText}>답변 생성중입니다.</p>
            <span className={styles.loadingDots} aria-hidden="true">
              ...
            </span>
          </div>
        ) : showPdfChoices ? (
          <div className={styles.pdfChoices}>
            <p>{!hasPageGroups ? "열려는 문서를 눌러 주세요."
              : hasDirectChoices ? "열려는 문서나 페이지를 눌러 주세요."
              : "문서를 펼쳐 열려는 페이지를 눌러 주세요."}</p>
            <ul className={styles.pdfGroups} aria-label="열 수 있는 PDF">
              {Array.from(pdfGroups, ([documentKey, pages]) => {
                const name = pages[0].document.document_name;
                const description = pages[0].description;
                const title = <span>{name}{description && <span className={styles.pdfGroupDescription}> - {description}</span>}</span>;
                const openPage = ({ document, page }: typeof pages[number]) => void openPdf({
                  documentKey, sourceDocName: name, pageRange: String(page), pageLabel: `p.${page}`,
                  chunkText: "", referenceLabel: name,
                }, document);
                if (pages.length === 1) {
                  const item = pages[0];
                  return (
                    <li key={documentKey} className={styles.pdfGroup}>
                      <button type="button" className={`${styles.pdfGroupToggle} ${styles.pdfDirectOpen}`}
                        onClick={() => openPage(item)}>
                        {title}
                        <span className={styles.pdfPageNumber}>{item.page}p</span>
                      </button>
                      {item.excerpt && <p className={`${styles.pdfPagePreview} ${styles.pdfDirectPreview}`}>
                        {item.excerpt.replace(/\s*\.{4,}.*$/, "").trim()}
                      </p>}
                    </li>
                  );
                }
                return (
                  <li key={documentKey} className={styles.pdfGroup}>
                    <details>
                      <summary className={styles.pdfGroupToggle}>
                        {title}
                        <ChevronDown size={16} aria-hidden="true" />
                      </summary>
                      <ul className={styles.pdfPages} aria-label={`${name} 페이지`}>
                        {pages.map((item) => {
                          const { document, excerpt, page } = item;
                          const preview = excerpt?.replace(/\s*\.{4,}.*$/, "").trim();
                          return (
                            <li key={document.asset_url}>
                              <button type="button" className={styles.pdfChoice} aria-label={`${name} ${page}페이지 열기`}
                                onClick={() => openPage(item)}>
                                <span className={styles.pdfPageNumber}>{page}p</span>
                                {preview && <span className={styles.pdfPagePreview}>{preview}</span>}
                              </button>
                            </li>
                          );
                        })}
                      </ul>
                    </details>
                  </li>
                );
              })}
            </ul>
            <p>이 문서 열기 요청은 이후 질문의 대화 맥락에 사용하지 않습니다.</p>
          </div>
        ) : (
          <div className={`${styles.markdownContent}${Array.isArray(message.metadata?.document_choices) ? ` ${styles.documentChoices}` : ""}`}>
            <ReactMarkdown
              remarkPlugins={[[remarkGfm, { singleTilde: false }], remarkAnswerFormatting,
                [remarkAnswerCallouts, { auto: !isThinking && !isInterrupted, warning: isThreeway, alarm: isThreeway }]]}
              rehypePlugins={[
                ...(isCompleteThreeway ? [rehypeAlarmHighlights, rehypeParameterHighlights] : []),
                ...(ladderAddresses && openAnswerSignal && Number.isFinite(Number(message.id)) ? [signalButtons(ladderAddresses)] : []),
              ]}
              components={{
                button: ({ value, children }) => <SignalButton address={String(value)}
                  onSelect={address => openAnswerSignal?.(address, Number(message.id), getLadderChunks(message.metadata))}>{children}</SignalButton>,
                section: ({ node, children }) => (
                  <AnswerCallout
                    title={String(node?.properties["data-callout-title"] ?? "")}
                    kind={calloutKind(node?.properties["data-callout-kind"])}
                    isGenerating={isThinking}
                  >{children}</AnswerCallout>
                ),
                p: ({ children, ...props }) => <p {...props}>{renderWithBreakTags(children)}</p>,
                li: ({ node, children, className, ...props }) => {
                  const parameter = isCompleteThreeway && isParameterListItem(node);
                  const itemClass = parameter ? [className, styles.parameterItem].filter(Boolean).join(" ") : className;
                  return <li {...props} className={itemClass}>{renderWithBreakTags(children)}</li>;
                },
                td: ({ children, ...props }) => <td {...props}>{renderWithBreakTags(children)}</td>,
                th: ({ children, ...props }) => <th {...props}>{renderWithBreakTags(children)}</th>,
                a: ({ href, children, ...props }) => {
                  const isCitation = href?.startsWith("#chunk-");
                  const citationMatch = href?.match(/^#chunk-(\d+)$/);
                  const isCitationActive =
                    isCitation &&
                    citationMatch &&
                    Number(citationMatch[1]) === selectedCitationChunkIndex;
                  return (
                    <a
                      {...props}
                      href={href}
                      aria-label={isCitation ? `참조 ${children}` : undefined}
                      title={isCitation && isThreeway ? "근거 카드와 PDF 원문 열기" : props.title}
                      className={
                        isCitation
                          ? `${styles.citationLink} ${
                              isCitationActive ? styles.citationLinkActive : ""
                            }`
                          : undefined
                      }
                      onClick={(event) => handleCitationClick(event, href)}
                    >
                      {children}
                    </a>
                  );
                },
              }}
            >
              {toCitationDisplayText(message.llmMode === "cms" ? formatCmsDateTime(message.text) : message.text, message.metadata)}
            </ReactMarkdown>
            {citationOpenError && <p role="alert">{citationOpenError}</p>}
          </div>
        )}
        {!isThinking && !isInterrupted && (
          <AssetPanel
            canExplainFigure={canExplainFigure}
            inline
            activeAssistantMessage={{
              message_id: message.id,
              content: message.text,
              metadata: message.metadata,
            }}
            selectedCitation={selectedCitationChunkIndex === null ? null : {
              messageId: message.id,
              chunkIndex: selectedCitationChunkIndex,
            }}
            onCitationSelect={(messageId, chunkIndex) => {
              handleActivate();
              onCitationSelect?.(messageId, chunkIndex);
            }}
          />
        )}
      </div>}
      {isInterrupted && onRetry && (
        <button type="button" className={styles.retryButton} onClick={onRetry}>다시 시도</button>
      )}
      {message.llmMode === "ladder" && !isThinking && !isInterrupted && (
        <LadderDiagrams
          chunks={message.metadata?.chunks ?? []}
          answerText={message.text}
          onSource={(index) => {
            handleActivate();
            onCitationSelect?.(message.id, index);
          }}
        />
      )}
      {!isThinking && !isInterrupted && (
        <AnswerFeedback key={message.id} messageId={Number(message.id)} initialFeedback={message.feedback} initialReason={message.reason} />
      )}
    </article>
  );
}
