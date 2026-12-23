import { useEffect, useMemo, useRef, useState } from "react";
import { ChevronDown, ChevronUp, FileText, Network, Workflow } from "lucide-react";
import type { ChatChunk, ChatMetadata, MessageItem, ThreewayBranch } from "@/types/chatApi";
import ChunkAsset from "./chunkAsset";
import LadderSignalOverlay from "./ladderSignalOverlay";
import { toCitationDisplayText } from "../answer/citationText";
import { formatCmsDateTime } from "@/utils/formatCmsDateTime";
import KnowledgeGraphPanel from "./knowledgeGraphPanel";
import ThreewayEvidenceGraph from "./threewayEvidenceGraph";
import CmsEvidence, { getAlarmManualDescription, getAlarmManualDefinition, parseCmsEvidence } from "./cmsEvidence";
import {
  getActiveMessage,
  getLadderChunks,
  getCitationDocumentRequest,
  getChunkPageLabel,
  getControllerDescription,
  getDisplayedAssetChunks,
  getMessageReferenceItems,
  getChunkByIndex,
  hasUnidentifiedPdf,
  getSelectedMessage,
  type CitationDocumentRequest,
  type SelectedCitation,
} from "./citationUtils";
import styles from "./citation.module.css";

const evidenceTabs = ["문서 근거", "도면·래더", "지식그래프"] as const;
const branchNames: Record<ThreewayBranch, string> = {
  I: "지식그래프",
  V: "벡터검색",
  M: "멀티모달",
  D: "부품·항목 번호 추가 검색",
};
const referenceGroups = ["I", "V", "M", "D", "unknown"] as const;

function evidenceBranch(chunk?: ChatChunk) {
  const branch = chunk?.threeway_branch;
  return branch && Object.hasOwn(branchNames, branch) ? branch : "unknown";
}

function documentName(chunk?: ChatChunk) {
  const name = chunk?.metadata.source_doc_name;
  return typeof name === "string" && name.trim() ? name : "문서명 없음";
}

function getEvidenceTab(chunk?: ChatChunk) {
  return chunk?.metadata.source_kind === "electrical" || chunk?.metadata.ladder_diagram || chunk?.metadata.container_type === "ladder"
    ? "도면·래더" : "문서 근거";
}

type CitationProps = {
  canExplainFigure?: boolean;
  isNewQuestion?: boolean;
  isCollapsed: boolean;
  onToggle: () => void;
  messages: MessageItem[];
  isLoading?: boolean;
  activeAssistantMessageId?: string | null;
  selectedCitation?: SelectedCitation;
  onCitationSelect?: (messageId: string, chunkIndex: number) => void;
  onDocumentOpen?: (documentRequest: CitationDocumentRequest) => Promise<void> | void;
};

export default function Citation({
  canExplainFigure = false,
  isNewQuestion = false,
  isCollapsed,
  onToggle,
  messages,
  isLoading = false,
  activeAssistantMessageId,
  selectedCitation,
  onCitationSelect,
  onDocumentOpen,
}: CitationProps) {
  const [isDetailOpen, setIsDetailOpen] = useState(false);
  const [documentError, setDocumentError] = useState<string | null>(null);
  const [isDocumentLoading, setIsDocumentLoading] = useState(false);
  const [activeTab, setActiveTab] = useState<string>("문서 근거");
  const [ladderSignalMessageId, setLadderSignalMessageId] = useState<number | null>(null);
  const selectedCitedButton = useRef<HTMLButtonElement>(null);

  const activeMessage = getActiveMessage(messages, activeAssistantMessageId);
  const latestAssistant = messages.findLast(message => message.role === "assistant");
  const isActiveMessageGenerating = isLoading && activeMessage?.message_id === latestAssistant?.message_id;
  const activeMetadata: ChatMetadata | undefined = activeMessage?.metadata;
  const ladderChunks = useMemo(() => getLadderChunks(activeMetadata), [activeMetadata]);
  const selectedMessage = getSelectedMessage(messages, selectedCitation);
  const threewaySelection = selectedMessage?.llm_mode === "3wayVer2" ? selectedCitation : null;
  const selectedChunk = getChunkByIndex(selectedMessage?.metadata, selectedCitation?.chunkIndex);
  const selectedAlarmCode = selectedChunk?.metadata?.source_kind === "cms"
    ? parseCmsEvidence(selectedChunk.document)?.code : null;
  const selectedChunks = selectedMessage?.metadata?.chunks?.length
    ? selectedMessage.metadata.chunks : selectedMessage?.metadata?.used_chunks ?? [];
  const alarmManual = selectedAlarmCode ? selectedChunks.find(chunk =>
    chunk.metadata.source_kind === "manual" && (chunk.metadata.matched_alarm_code === selectedAlarmCode
      || (Array.isArray(chunk.metadata.matched_alarm_codes) && chunk.metadata.matched_alarm_codes.includes(selectedAlarmCode))))
    ?? selectedChunks.find(chunk => chunk.metadata.source_kind === "manual"
      && getAlarmManualDescription(chunk.document, selectedAlarmCode)) : undefined;
  const alarmDescription = alarmManual ? getAlarmManualDescription(alarmManual.document, selectedAlarmCode) : null;
  const referenceLabelMap = new Map(getMessageReferenceItems(selectedMessage ?? activeMessage).map((item) => [item.chunkIndex, item.label]));
  const referenceItems = getMessageReferenceItems(activeMessage);
  const activeChunks = activeMetadata?.chunks?.length
    ? activeMetadata.chunks
    : activeMetadata?.used_chunks ?? [];
  const referenceCards = referenceItems.map((item) => ({
    ...item,
    chunk: activeChunks.find((chunk) => chunk.index === item.chunkIndex)
      ?? activeMetadata?.used_chunks?.find((chunk) => chunk.index === item.chunkIndex),
  }));
  const visibleCards = referenceCards.filter(card => getEvidenceTab(card.chunk) === activeTab);
  const showThreewayEvidence = activeMessage?.llm_mode === "3wayVer2" && activeTab === "문서 근거"
    && !activeMetadata?.scope_blocked && !activeMetadata?.document_open_request && !activeMetadata?.document_choices
    && !activeMetadata?.opened_document && activeMetadata?.ui_action?.type !== "open_document"
    && (!isActiveMessageGenerating || activeChunks.length > 0);
  const otherChunks = activeChunks.filter(chunk =>
    (chunk.metadata.source_kind === "threeway" || activeMessage?.llm_mode === "3wayVer2") &&
    getEvidenceTab(chunk) === activeTab && !referenceItems.some(item => item.chunkIndex === chunk.index));
  const EmptyIcon = activeTab === "도면·래더" ? Workflow : activeTab === "지식그래프" ? Network : FileText;
  const selectedReferenceNumber = selectedCitation
    ? (referenceLabelMap.get(selectedCitation.chunkIndex) ?? selectedCitation.chunkIndex)
    : null;
  const selectedReferenceLabel = selectedReferenceNumber !== null
    ? `참조${selectedReferenceNumber}`
    : null;
  const selectedAssetPath =
    typeof selectedChunk?.metadata?.asset_path === "string" &&
    selectedChunk.metadata.asset_path.length > 0
      ? selectedChunk.metadata.asset_path
      : null;
  const selectedContainerType =
    typeof selectedChunk?.metadata?.container_type === "string"
      ? selectedChunk.metadata.container_type
      : undefined;
  const selectedLinkedAssets = selectedChunk && (selectedChunk.metadata.source_kind === "paddleocr" || Array.isArray(selectedChunk.metadata.related_assets))
    ? getDisplayedAssetChunks(selectedMessage?.metadata, selectedMessage?.content).filter(chunk => chunk.index === selectedChunk.index)
    : [];
  const selectedDocumentRequest = getCitationDocumentRequest(selectedMessage, selectedCitation);

  useEffect(() => {
    setDocumentError(null);
  }, [selectedCitation?.messageId, selectedCitation?.chunkIndex]);

  useEffect(() => {
    setActiveTab(tab => tab === "지식그래프" ? tab : "문서 근거");
  }, [activeMessage?.message_id, isNewQuestion]);

  useEffect(() => {
    if (selectedChunk) setActiveTab(getEvidenceTab(selectedChunk));
  }, [selectedChunk, threewaySelection]);

  useEffect(() => {
    if (isCollapsed || !selectedCitation) {
      setIsDetailOpen(false);
      return;
    }

    setIsDetailOpen(true);
  }, [isCollapsed, selectedCitation]);

  useEffect(() => {
    const button = selectedCitedButton.current;
    if (!button || !showThreewayEvidence || isCollapsed || !isDetailOpen) return;
    const scrollOptions = { block: "start", inline: "nearest", container: "nearest" } as const;
    button.scrollIntoView?.(scrollOptions);
  }, [selectedCitation, selectedChunk?.index, showThreewayEvidence, isCollapsed, isDetailOpen]);

  const handleReferenceCardClick = (messageId: string, chunkIndex: number) => {
    const isSelected =
      selectedCitation?.messageId === messageId &&
      selectedCitation.chunkIndex === chunkIndex;

    if (isSelected) {
      setIsDetailOpen((prev) => !prev);
      return;
    }

    onCitationSelect?.(messageId, chunkIndex);
  };

  const handleOpenDocument = async () => {
    if (!selectedDocumentRequest) return;

    setIsDocumentLoading(true);
    setDocumentError(null);

    try {
      await onDocumentOpen?.(selectedDocumentRequest);
    } catch {
      setDocumentError("참고문서를 찾을 수 없습니다.");
    } finally {
      setIsDocumentLoading(false);
    }
  };

  const referenceDetail = selectedCitation ? (
    <div className={styles.inlineReferenceDetail}>
          {selectedChunk ? (
            <div className={styles.chunkCard}>
              {selectedChunk.metadata?.source_kind === "cms" ? <>
                <CmsEvidence text={selectedChunk.document} manualDescription={alarmDescription}
                  manualDefinition={alarmManual ? getAlarmManualDefinition(alarmManual.document, selectedAlarmCode) : null} />
                {selectedAlarmCode ? <div className={styles.chunkBodyBlock}>
                  <p className={styles.chunkBodyTitle}>연결된 장비 매뉴얼</p>
                  {alarmManual ? <>
                    <p>{String(alarmManual.metadata.source_doc_name)} · {getChunkPageLabel(alarmManual) ?? "페이지 미기록"}</p>
                    <p className={styles.chunkDocument}>{alarmManual.document}</p>
                    <button type="button" className={styles.openDocumentButton}
                      onClick={() => onCitationSelect?.(selectedCitation.messageId, alarmManual.index)}>
                      매뉴얼 근거 보기
                    </button>
                  </> : <p>이 답변에서 해당 알람 코드와 일치하는 장비 매뉴얼 근거를 찾지 못했습니다.</p>}
                </div> : null}
              </> : <>
              {selectedDocumentRequest && <div className={styles.documentActionBlock}>
                <button
                  type="button"
                  className={styles.openDocumentButton}
                  onClick={handleOpenDocument}
                  disabled={isDocumentLoading}
                >
                  {isDocumentLoading ? "문서 여는 중..." : "참고문서 열기"}
                </button>
                {documentError ? (
                  <p className={styles.documentError}>{documentError}</p>
                ) : null}
              </div>}
              <div className={styles.chunkBodyBlock}>
                <p className={styles.chunkBodyTitle}>근거 원문</p>
                <p className={styles.chunkDocument}>{selectedChunk.document}</p>
              </div>
              {selectedAssetPath ? (
                <ChunkAsset
                  figureMessageId={canExplainFigure ? Number(selectedCitation.messageId) : undefined}
                  key={`${selectedChunk.index}-${selectedAssetPath}`}
                  assetPath={selectedAssetPath}
                  assetType={selectedContainerType}
                  referenceLabel={selectedReferenceLabel ?? "선택 참조"}
                />
              ) : null}
              {selectedLinkedAssets.length > 0 && <div className={styles.chunkBodyBlock}>
                <p className={styles.chunkBodyTitle}>연결된 표·그림 ({selectedLinkedAssets.length})</p>
                {selectedLinkedAssets.map(chunk => (
                  <ChunkAsset
                    key={String(chunk.metadata.asset_path)}
                    figureMessageId={canExplainFigure ? Number(selectedCitation.messageId) : undefined}
                    assetPath={String(chunk.metadata.asset_path)}
                    assetType={String(chunk.metadata.container_type)}
                    referenceLabel={typeof chunk.metadata.label === "string" && chunk.metadata.label ? chunk.metadata.label : selectedReferenceLabel ?? "선택 참조"}
                  />
                ))}
              </div>}
              </>}
            </div>
          ) : isLoading && activeMessage ? (
            <div className={styles.chunkCardSkeleton} aria-hidden="true">
              <div className={styles.skeletonLine} />
              <div className={`${styles.skeletonLine} ${styles.skeletonLineShort}`} />
              <div className={styles.skeletonBlock} />
              <div className={styles.skeletonBlockTall} />
            </div>
          ) : (
            <p className="pane-placeholder">
              답변의 [참조]를 클릭하면 해당 청크가 표시됩니다.
            </p>
          )}

    </div>
  ) : null;

  return (
    <div className={styles.citationRoot}>
      <div
        className={`${styles.citationHeader} ${
          isCollapsed ? styles.citationHeaderCollapsed : ""
        }`}
      >
        {!isCollapsed ? (
          <div className={styles.citationTitleGroup}>
            <h2 className="pane-title">인용 근거</h2>
          </div>
        ) : null}
        <button
          type="button"
          className={styles.citationToggle}
          onClick={onToggle}
          aria-expanded={!isCollapsed}
          aria-label={isCollapsed ? "인용 근거 펼치기" : "인용 근거 접기"}
        >
          {isCollapsed ? <ChevronDown size={19} aria-hidden="true" /> : <ChevronUp size={19} aria-hidden="true" />}
        </button>
      </div>

      <div
        className={`${styles.citationBody} ${
          isCollapsed ? styles.citationBodyHidden : styles.citationBodyVisible
        }`}
        aria-hidden={isCollapsed}
      >
        {!isCollapsed && <>
          <div className={styles.emptyTabs} aria-label="근거 유형">
            {evidenceTabs.map(tab => {
              const count = referenceCards.filter(card => getEvidenceTab(card.chunk) === tab).length;
              return <button key={tab} type="button" aria-pressed={activeTab === tab}
                onClick={() => { setActiveTab(tab); setIsDetailOpen(false); setLadderSignalMessageId(null); }}>
                {tab}{count > 0 && <span className={styles.citationCount}>{count}</span>}
              </button>;
            })}
          </div>
          {activeMessage && activeTab === "도면·래더" && ladderChunks.length > 0 && <>
            <button type="button" className={styles.ladderSignalButton} aria-haspopup="dialog"
              onClick={() => setLadderSignalMessageId(activeMessage.message_id)}>
              <Workflow size={17} aria-hidden="true" />
              연결 장비 래더 신호 확인
            </button>
            {ladderSignalMessageId === activeMessage.message_id && <LadderSignalOverlay key={activeMessage.message_id} messageId={activeMessage.message_id}
              chunks={ladderChunks}
              onClose={() => setLadderSignalMessageId(null)}
            />}
          </>}
          {activeTab === "지식그래프" && !activeMetadata?.scope_blocked ? renderKnowledgeGraph() : !showThreewayEvidence && visibleCards.length === 0 && otherChunks.length === 0 && <div className={styles.emptyEvidence} role="status">
            <EmptyIcon size={50} strokeWidth={1.6} aria-hidden="true" />
            <h3>{isNewQuestion ? "답변의 근거가 모이는 곳" : `${activeTab}가 없습니다`}</h3>
            <p>{isLoading ? "답변과 관련된 근거를 확인하고 있어요." : isNewQuestion ? <>
              질문하면 관련 문서와 도면,<br />지식 연결을 여기에서 확인할 수 있어요.
            </> : "이 답변에 연결된 근거가 있으면 여기에 표시됩니다."}</p>
          </div>}
        </>}
        {activeMessage && (showThreewayEvidence || visibleCards.length > 0 || otherChunks.length > 0) ? (
          <section className={styles.referenceCardsArea} aria-label="참조 요약">
            <div className={styles.referenceCardList}>
              {showThreewayEvidence &&
                <h3 className={styles.evidenceHeading}><strong>답변에서 인용한 근거 {visibleCards.length}개</strong></h3>
              }
              {visibleCards.map(({ chunkIndex, label, chunk }) => renderReferenceCard(chunkIndex, chunk, label))}
              {showThreewayEvidence ? <>
                <h3 className={styles.evidenceHeading}>참고 근거 {otherChunks.length}개</h3>
                {referenceGroups.map(branch => {
                  const chunks = otherChunks.filter(chunk => evidenceBranch(chunk) === branch);
                  if (!chunks.length) return null;
                  return <details key={`${activeMessage.message_id}-${branch}`} className={styles.otherEvidence}>
                    <summary>{branch === "unknown" ? "경로 미기록" : `${branch} - ${branchNames[branch]}`} {chunks.length}개</summary>
                    {chunks.map(chunk => renderReferenceCard(chunk.index, chunk))}
                  </details>;
                })}
              </> : otherChunks.length > 0 && <details key={activeMessage.message_id} className={styles.otherEvidence}>
                <summary>참고 근거 {otherChunks.length}개</summary>
                {otherChunks.map(chunk => renderReferenceCard(chunk.index, chunk))}
              </details>}
            </div>
          </section>
        ) : null}
      </div>
    </div>
  );

  function renderKnowledgeGraph() {
    if (activeMessage?.llm_mode === "3wayVer2") {
      const messageId = String(activeMessage.message_id);
      const question = messages.slice(0, messages.indexOf(activeMessage)).findLast(
        message => message.role === "user" && message.session_id === activeMessage.session_id
      );
      return <ThreewayEvidenceGraph key={messageId} message={activeMessage} question={question?.content ?? ""}
        isGenerating={isActiveMessageGenerating} />;
    }
    return <KnowledgeGraphPanel
      key={activeMessage?.message_id ?? "new-question"}
      messageId={isNewQuestion ? undefined : activeMessage?.message_id}
      originalAnswer={activeMessage ? toCitationDisplayText(
        activeMessage.llm_mode === "cms" ? formatCmsDateTime(activeMessage.content) : activeMessage.content,
        activeMessage.metadata ?? undefined,
      ) : ""}
      isGenerating={isActiveMessageGenerating}
    />;
  }

  function renderReferenceCard(chunkIndex: number, chunk?: ChatChunk, label?: number) {
    if (!activeMessage) return null;
    const messageId = String(activeMessage.message_id);
    const isExpanded = selectedCitation?.messageId === messageId && selectedCitation.chunkIndex === chunkIndex && isDetailOpen;
    const isThreewayCitation = showThreewayEvidence && label !== undefined;
    const sourceDocName = documentName(chunk);
    const displayDescription = isThreewayCitation ? getControllerDescription(activeMetadata, sourceDocName) : "";
    const documentTitle = <strong className={`${styles.referenceCardDocument} ${isThreewayCitation ? styles.citedDocumentName : ""}`}
      title={isThreewayCitation ? sourceDocName : undefined}>
      {sourceDocName}
    </strong>;
    const isCms = chunk?.metadata?.source_kind === "cms";
    const knowledgeRow = chunk?.metadata?.source_kind === "waff_knowledge" ? chunk.metadata.source_row : null;
    const score = chunk?.similarity ?? chunk?.rrf_score ?? chunk?.bm25_score;
    const branch = evidenceBranch(chunk);
    const rankLabel = chunk?.retrieval_rank ? `검색 순위 ${chunk.retrieval_rank}` : null;

    return (
      <article key={chunkIndex} className={`${styles.referenceCard} ${isExpanded ? styles.referenceCardActive : ""}`}>
        <button type="button" className={styles.referenceCardToggle} aria-expanded={isExpanded}
          ref={isThreewayCitation && isExpanded ? selectedCitedButton : undefined}
          onClick={() => handleReferenceCardClick(messageId, chunkIndex)}>
          <span className={`${styles.referenceCardMeta} ${isThreewayCitation ? styles.citedCardMeta : ""}`}>
            {label !== undefined && <span className={styles.referenceCardNumber}>{label}</span>}
            {isThreewayCitation ? <strong className={styles.citedBranchLabel}
              title={branch === "unknown" ? undefined : branchNames[branch]}>
              {branch === "unknown" ? "경로 미기록" : <>
                <abbr className={styles.branchBadge}>{branch}</abbr> - {branchNames[branch]}
              </>}
            </strong> : showThreewayEvidence && branch !== "unknown" && <abbr className={styles.branchBadge}
              title={branchNames[branch]} aria-label={`${branch} - ${branchNames[branch]}`}>{branch}</abbr>}
            <span className={styles.referenceCardScore} title={isThreewayCitation ? rankLabel ?? "검색 순위 미기록" : undefined}>
              {isThreewayCitation ? <><span className={styles.rankPrefix}>검색 </span>순위 {chunk?.retrieval_rank ?? "미기록"}</>
                : isCms ? "DB 조회 근거" : typeof score === "number" ? `관련도 ${score.toFixed(3)}` : rankLabel ?? "참조 문서"}
            </span>
            {!isCms && <span className={styles.referenceCardPage}>
              {typeof knowledgeRow === "number" ? `원문 ${knowledgeRow}행` : getChunkPageLabel(chunk) ?? "페이지 -"}
            </span>}
            {isExpanded ? <ChevronUp size={16} aria-hidden="true" /> : <ChevronDown size={16} aria-hidden="true" />}
          </span>
          {displayDescription ? <span className={styles.citedDocumentCaption}>
            {documentTitle}
            <small className={styles.controllerDescription} title={displayDescription}>{displayDescription}</small>
          </span> : documentTitle}
          {chunk?.metadata.page_verified === false && <small className={styles.referenceCardScore}>
            {hasUnidentifiedPdf(chunk) ? "등록된 원본 PDF를 확인할 수 없습니다." : "원문 위치 미확인"}
          </small>}
        </button>
        {isExpanded && referenceDetail}
      </article>
    );
  }
}
