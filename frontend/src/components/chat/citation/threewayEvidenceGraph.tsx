import { useMemo, useRef, useState, useSyncExternalStore } from "react";
import { createPortal } from "react-dom";
import { Maximize2, Network, X } from "lucide-react";
import type { MessageItem, ResolvedDocument } from "@/types/chatApi";
import { resolveDocument } from "@/services/documentApi";
import { translateGraphRelations } from "@/services/knowledgeGraphApi";
import { getChunkPageLabel, getControllerDescription, getCitationDocumentRequest, hasUnidentifiedPdf, type CitationDocumentRequest } from "./citationUtils";
import { buildThreewayGraph, graphFocus } from "./threewayGraphModel";
import GraphCanvas from "./graphCanvas";
import PdfDocumentViewer from "./pdfDocumentViewer";
import panelStyles from "./knowledgeGraphPanel.module.css";
import styles from "./threewayEvidenceGraph.module.css";

type Props = {
  message: MessageItem;
  question: string;
  isGenerating: boolean;
};

type GraphPdf = { index: number; request: CitationDocumentRequest; document?: ResolvedDocument; error?: boolean };

function onViewportResize(update: () => void) {
  window.addEventListener("resize", update);
  return () => window.removeEventListener("resize", update);
}

export default function ThreewayEvidenceGraph({ message, question, isGenerating }: Props) {
  // An empty string marks a pending request and null lets the user retry that predicate.
  const [translations, setTranslations] = useState(new Map<string, string | null>());
  const graph = useMemo(() => buildThreewayGraph(message, question, translations), [message, question, translations]);
  const [expanded, setExpanded] = useState(false);
  const [selected, setSelected] = useState("");
  const [pdf, setPdf] = useState<GraphPdf | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const stacked = useSyncExternalStore(onViewportResize, () => window.innerWidth <= 1024, () => false);
  const focus = useMemo(() => graphFocus(graph, selected), [graph, selected]);
  const source = graph.sources.get(selected);
  const node = graph.nodes.find(n => n.id === selected);
  const description = node?.kind === "document" && getControllerDescription(message.metadata, node.label);
  const cited = [...graph.references].sort((a, b) => a[1] - b[1]).map(([id]) => graph.sources.get(id)!.index);
  const uncited = [...graph.sources].filter(([id]) => !graph.references.has(id)).map(([, chunk]) => chunk.index);
  const selectedRelations = selected ? [...graph.relations].filter(([id]) => focus.edges.has(id)) : [];
  const untranslated = new Map(selectedRelations.filter(([, r]) => !r.labelKo && translations.get(r.predicate) !== "")
    .map(([, r]) => [r.predicate, r.index]));
  const selectedSources = selected ? [...graph.sources].filter(([id]) => focus.nodes.has(id)) : [];

  function referenceName(id: string) {
    const ref = graph.references.get(id);
    return `${graph.nodeBadges.get(id)} · ${ref === undefined ? "참고 근거" : `본문 참조 ${ref}`}`;
  }

  async function translateSelected() {
    const requested = [...untranslated];
    setTranslations(previous => new Map([...previous, ...requested.map(([key]) => [key, ""] as const)]));
    for (let start = 0; start < requested.length; start += 32) {
      const batch = requested.slice(start, start + 32);
      const result = await translateGraphRelations(message.message_id, batch.map(([, index]) => index))
        .catch(() => new Map<string, string>());
      setTranslations(previous => new Map([...previous, ...batch.map(([key]) => [key, result.get(key) || null] as const)]));
    }
  }

  function closeGraph() {
    dialog.current?.close();
    setExpanded(false);
  }

  function select(id: string) {
    const next = id === selected || id === "question" ? "" : id;
    setSelected(next);
    if (!pdf || !next) return;
    const children = graph.edges.filter(edge => edge.kind === "contains" && edge.source === next).map(edge => edge.target);
    if (children.includes(`source:${pdf.index}`)) return;
    const chunk = graph.sources.get(children.find(source => graph.references.has(source)) ?? children[0] ?? next);
    if (chunk && pdf.index !== chunk.index) void openPdf(chunk.index);
  }

  async function openPdf(index: number) {
    if (pdf?.index === index && !pdf.error) return;
    const request = getCitationDocumentRequest(message, { messageId: String(message.message_id), chunkIndex: index });
    if (!request) { setPdf(null); return; }
    const target: GraphPdf = { index, request };
    setPdf(target);
    try {
      const document = await resolveDocument(request.sourceDocName, request.pageRange, request.sourcePdfPath);
      setPdf(current => current === target ? { ...target, document } : current);
    } catch {
      setPdf(current => current === target ? { ...target, error: true } : current);
    }
  }

  function turnPage(page: number) {
    if (!pdf?.document) return;
    setPdf({ ...pdf, document: { ...pdf.document, page, asset_url: pdf.document.asset_url.split("#")[0] + "#page=" + page } });
  }

  if (isGenerating || !graph.sources.size) {
    return <div className={panelStyles.state} role="status"><Network size={34} aria-hidden="true" />
      <p>{isGenerating ? "답변 생성 중입니다. 완료되면 I 경로 근거를 표시합니다." : "이 답변에 저장된 I 경로 근거가 없습니다."}</p>
    </div>;
  }

  const canvas = <div className={expanded ? styles.frame : `${styles.frame} ${styles.previewFrame}`}>
    <div className={styles.legend} aria-label="이 답변의 I 근거 번호">
      <p><strong>인용한 I 근거</strong> {cited.join(", ") || "없음"}</p>
      <p><strong>참고 I 근거</strong> {uncited.join(", ") || "없음"}</p>
    </div>
    <div className={styles.graphKey} role="group" aria-label="그래프 범례">
      <strong>범례</strong>
      <span><i className={styles.dashedSample} role="img" aria-label="점선" />질문 → 문서</span>
      <span><i className={styles.solidSample} role="img" aria-label="실선" />문서 → 근거 → 개체</span>
      <span><i className={styles.arrowSample} role="img" aria-label="보라색 화살표" />개체 간 관계</span>
      <span className={styles.legendState}><i className={styles.activeSample} role="img" aria-label="파랑" />
        <span aria-hidden={!!selected}>인용 경로</span><span aria-hidden={!selected}>선택한 경로</span></span>
      <span className={styles.legendState}><i className={styles.mutedSample} role="img" aria-label="회색" />
        <span aria-hidden={!!selected}>미인용 경로</span><span aria-hidden={!selected}>선택 밖의 경로</span></span>
    </div>
    <GraphCanvas nodes={graph.nodes} edges={graph.edges} selected={selected} onSelect={select} view="triple"
      evidence={{ nodeBadges: graph.nodeBadges, references: graph.references, activeNodes: focus.nodes, activeEdges: focus.edges }} />
    {selected ? <div key={selected} className={styles.detail} aria-label="선택한 근거 경로">
      <div className={styles.detailHeader}>
        <strong>{source ? referenceName(selected) : node?.label ?? "개체 관계"}</strong>
        <button type="button" onClick={() => select("")}>선택 해제</button>
      </div>
      {description && <p>{description}</p>}
      {source && <p>{node?.document} · {node?.pages}</p>}
      {selectedRelations.map(([id, relation]) => <div key={id}>
        <p><strong>{relation.labelKo === relation.label ? "원문 (한국어)" : "원문"}</strong> {relation.label}</p>
        {relation.labelKo !== relation.label && <p><strong>한국어</strong> {relation.labelKo || (
          translations.get(relation.predicate) === "" ? "번역 중…" :
          translations.get(relation.predicate) === null ? "번역을 불러오지 못했습니다." : "번역 정보 없음"
        )}</p>}
      </div>)}
      {untranslated.size > 0 && <button type="button" onClick={translateSelected}>
        {Array.from(untranslated.keys()).some(key => translations.get(key) === null) ? "번역 다시 시도" : "한국어 번역"}
      </button>}
      {!source && selectedSources.map(([id, chunk]) => {
        const pages = getChunkPageLabel(chunk) ?? "쪽수 미기록";
        const name = referenceName(id);
        const docName = typeof chunk.metadata.source_doc_name === "string" ? chunk.metadata.source_doc_name : "";
        if (hasUnidentifiedPdf(chunk)) return <p key={id}>{name} · {pages} · 등록된 원본 PDF를 확인할 수 없습니다.</p>;
        return node?.kind === "document" && docName
          ? <button key={id} className={styles.pageChoice} type="button" aria-label={`${name} · ${pages} PDF 원문 열기`}
              aria-pressed={pdf?.index === chunk.index} onClick={() => void openPdf(chunk.index)}>{name} · {pages} ↗</button>
          : <p key={id}>{name} · {docName || "문서명 미기록"} · {pages}</p>;
      })}
      {source && (hasUnidentifiedPdf(source) ? <p>등록된 원본 PDF를 확인할 수 없습니다.</p>
        : typeof source.metadata.source_doc_name === "string" && source.metadata.source_doc_name.trim() &&
          <button type="button" onClick={() => void openPdf(source.index)}>PDF 원문 열기</button>)}
    </div> : <div className={styles.detail}>
      <p className={styles.selectionHint}>노드나 관계선을 선택하면 여기에 근거가 표시됩니다.</p>
    </div>}
  </div>;

  const range = pdf?.request.pageRange?.match(/^(\d+)\s*[-~]\s*(\d+)$/);
  const page = pdf?.document?.page;
  const viewer = pdf && <aside className={styles.pdfPreview} role="dialog" aria-label="근거 PDF 원문">
    <header className={styles.pdfHeader}>
      <strong>PDF 원문 · I {pdf.index}</strong>
      {range && page && Number(range[2]) > Number(range[1]) && <>
        <button type="button" aria-label="이전 근거 쪽" disabled={page <= Number(range[1])} onClick={() => turnPage(page - 1)}>‹</button>
        <span>{page}쪽</span>
        <button type="button" aria-label="다음 근거 쪽" disabled={page >= Number(range[2])} onClick={() => turnPage(page + 1)}>›</button>
      </>}
      <button type="button" aria-label="근거 PDF 닫기" onClick={() => setPdf(null)}><X size={16} /></button>
    </header>
    {pdf.document ? <PdfDocumentViewer {...pdf.request} document={pdf.document} variant="embedded" fitWidth
      pageLabel={page ? `p.${page}` : pdf.request.pageLabel} /> : pdf.error
      ? <p role="alert">PDF 원문을 열 수 없습니다. <button type="button" onClick={() => void openPdf(pdf.index)}>다시 시도</button></p>
      : <p role="status">PDF 원문을 불러오는 중입니다.</p>}
  </aside>;

  return <section className={panelStyles.panel} aria-label="I 경로 지식그래프">
    <header className={panelStyles.viewerHeader}><h3>지식그래프 미리보기</h3>
      <button type="button" aria-label="지식그래프 크게 보기" aria-haspopup="dialog"
        onClick={() => { dialog.current?.showModal(); setExpanded(true); }}><Maximize2 size={16} aria-hidden="true" />크게 보기</button>
    </header>
    {!expanded && canvas}
    {!expanded && viewer && (stacked ? viewer : createPortal(viewer, document.body))}
    <dialog ref={dialog} className={styles.dialog} aria-label="지식그래프 크게 보기" onClose={() => setExpanded(false)}
      onCancel={event => { if (pdf) { event.preventDefault(); setPdf(null); } }}>
      <header className={panelStyles.viewerHeader}><h2><Network size={20} aria-hidden="true" />지식그래프</h2>
        <button type="button" aria-label="지식그래프 닫기" onClick={closeGraph}><X size={18} aria-hidden="true" /></button>
      </header>{expanded && <div className={styles.expandedContent}>{canvas}{viewer}</div>}
    </dialog>
  </section>;
}
