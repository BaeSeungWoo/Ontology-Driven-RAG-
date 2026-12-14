import type { ChatChunk, ChatMetadata, MessageItem } from "@/types/chatApi";
import { electricalClaimText } from "./electricalEvidence";

export function getControllerDescription(metadata: ChatMetadata | undefined, documentName: string) {
  const description = metadata?.controller_descriptions?.[documentName];
  return typeof description === "string"
    ? description.replace(/\s*\([A-Z]+-?\d[\w/-]*,\s*(?:국문|영문|일문)\)\s*$/i, "")
    : "";
}

export function getLadderChunks(metadata?: ChatMetadata) {
  const chunks = metadata?.chunks?.length ? metadata.chunks : metadata?.used_chunks ?? [];
  return chunks.filter(chunk => chunk.metadata.ladder_diagram)
    .sort((a, b) => (a.retrieval_rank ?? a.index) - (b.retrieval_rank ?? b.index));
}

export type SelectedCitation = {
  messageId: string;
  chunkIndex: number;
} | null;

export type CitationDocumentRequest = {
  documentKey: string;
  sourceDocName: string;
  sourcePdfPath?: string;
  pageVerified?: boolean;
  pageRange: string | null;
  pageLabel: string | null;
  chunkText: string;
  referenceLabel: string;
  answerEvidenceText?: string;
};

export function getLatestAssistantMessage(messages: MessageItem[]): MessageItem | undefined {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (message.role === "assistant" && message.metadata) return message;
  }
  return undefined;
}

export function getActiveMessage(
  messages: MessageItem[],
  activeAssistantMessageId?: string | null
): MessageItem | undefined {
  if (activeAssistantMessageId) {
    const activeMessage = messages.find(
      (message) =>
        message.role === "assistant" &&
        String(message.message_id) === activeAssistantMessageId
    );
    if (activeMessage) return activeMessage;
  }

  return getLatestAssistantMessage(messages);
}

export function getSelectedMessage(
  messages: MessageItem[],
  selectedCitation?: SelectedCitation
): MessageItem | undefined {
  if (!selectedCitation) return undefined;
  return messages.find(
    (message) => String(message.message_id) === selectedCitation.messageId
  );
}

export function getChunkByIndex(metadata: ChatMetadata | undefined, index?: number): ChatChunk | undefined {
  return metadata?.chunks?.find(chunk => chunk.index === index)
    ?? metadata?.used_chunks?.find(chunk => chunk.index === index);
}

export function getReferenceLabelMap(answerText = "") {
  const labelMap = new Map<number, number>();
  const citationPattern = /\[chunk:(\d+)\]/gi;
  let match: RegExpExecArray | null;

  while ((match = citationPattern.exec(answerText)) !== null) {
    const chunkIndex = Number(match[1]);
    if (!labelMap.has(chunkIndex)) {
      labelMap.set(chunkIndex, labelMap.size + 1);
    }
  }

  return labelMap;
}

export function getReferenceItems(answerText = "", metadata?: ChatMetadata) {
  const availableIndexes = new Set([
    ...(metadata?.chunks ?? []), ...(metadata?.used_chunks ?? []),
  ].map((chunk) => chunk.index));
  return Array.from(getReferenceLabelMap(answerText).entries())
    .filter(([chunkIndex]) => availableIndexes.has(chunkIndex))
    .map(([chunkIndex], index) => ({ chunkIndex, label: index + 1 }));
}

// The rendered answer is authoritative, including while streaming or loading history.
export function getDisplayedAssetChunks(metadata?: ChatMetadata, answerText?: string): ChatChunk[] {
  const cited = answerText === undefined ? null : getReferenceLabelMap(answerText);
  const used = cited
    ? (metadata?.chunks ?? metadata?.used_chunks ?? []).filter(chunk => cited.has(chunk.index))
    : metadata?.used_chunks ?? [];
  const assets = used.flatMap(chunk => {
    if (Array.isArray(chunk.metadata.related_assets)) {
      return chunk.metadata.related_assets.filter((asset): asset is {
        asset_path: string; container_type: "pictures" | "tables"; label?: string;
      } => !!asset && typeof asset.asset_path === "string" && !!asset.asset_path &&
        (asset.container_type === "pictures" || asset.container_type === "tables"))
        .map(asset => ({ ...chunk, metadata: { ...chunk.metadata, ...asset } }));
    }
    if (chunk.metadata.source_kind === "paddleocr") {
      const paths = chunk.metadata.page_image_paths;
      if (!Array.isArray(paths)) return [];
      return paths.filter((path): path is string => typeof path === "string" && !!path).map(path => ({ ...chunk, metadata: {
        ...chunk.metadata, container_type: "pictures", asset_path: path,
      } }));
    }
    return typeof chunk.metadata.asset_path === "string" && chunk.metadata.asset_path.length > 0 &&
      (chunk.metadata.container_type === "pictures" || chunk.metadata.container_type === "tables") ? [chunk] : [];
  });
  const seen = new Set<string>();
  return assets.filter((chunk) => {
    const key = `${chunk.metadata.container_type}:${chunk.metadata.asset_path}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

export function getMessageReferenceItems(message?: Pick<MessageItem, "content" | "llm_mode" | "metadata">) {
  return getReferenceItems(message?.content, message?.metadata);
}

function toPageLabel(range: unknown): string | null {
  if (typeof range !== "string") return null;
  const normalized = range.trim();
  if (!normalized) return null;

  const rangeMatch = normalized.match(/^(\d+)\s*-\s*(\d+)$/);
  if (rangeMatch) {
    const [, start, end] = rangeMatch;
    return start === end ? `p.${start}` : `p.${start}~p.${end}`;
  }

  return /^\d+$/.test(normalized)
    ? `p.${normalized}`
    : `p.${normalized.replace(/\s*-\s*/g, "~")}`;
}

export function getChunkPageRange(chunk?: ChatChunk): string | null {
  const pageRange = typeof chunk?.metadata?.page_range === "string" ? chunk.metadata.page_range : null;
  if (pageRange) return pageRange;

  const pages = chunk?.metadata?.pages;
  if (pages && typeof pages === "object" && "range" in pages && typeof pages.range === "string") {
    return pages.range;
  }

  return null;
}

export function getChunkPageLabel(chunk?: ChatChunk): string | null {
  const label = toPageLabel(getChunkPageRange(chunk));
  return label && chunk?.metadata.page_verified === false ? `색인 ${label}` : label;
}

export function hasUnidentifiedPdf(chunk?: ChatChunk): boolean {
  return chunk?.metadata.page_verified === false && !chunk.metadata.source_pdf_path?.trim();
}

export function getCitationDocumentRequest(
  message: Pick<MessageItem, "content" | "metadata" | "llm_mode"> | undefined,
  selectedCitation?: SelectedCitation
): CitationDocumentRequest | null {
  if (!message || !selectedCitation) return null;

  const selectedChunk = getChunkByIndex(message.metadata, selectedCitation.chunkIndex);
  if (selectedChunk?.metadata?.source_kind === "cms" || selectedChunk?.metadata?.source_kind === "waff_knowledge") return null;
  const sourceDocName =
    typeof selectedChunk?.metadata?.source_doc_name === "string"
      ? selectedChunk.metadata.source_doc_name
      : null;

  if (!selectedChunk || !sourceDocName || hasUnidentifiedPdf(selectedChunk)) return null;

  const extension = sourceDocName.trim().match(/\.([a-z0-9]+)$/i)?.[1];
  // The 3way worker stores the PDF stem, which may itself end in ".02" or ".rev".
  if (selectedChunk.metadata.source_kind !== "threeway" && extension && extension.toLowerCase() !== "pdf") return null;

  const pageRange = getChunkPageRange(selectedChunk);
  const referenceLabelMap = new Map(getMessageReferenceItems(message).map((item) => [item.chunkIndex, item.label]));
  const referenceLabel = referenceLabelMap.has(selectedCitation.chunkIndex)
    ? `참조${referenceLabelMap.get(selectedCitation.chunkIndex)}`
    : selectedChunk.metadata.source_kind === "threeway" || message.llm_mode === "3wayVer2"
      ? "참고 근거" : `참조${selectedCitation.chunkIndex}`;

  return {
    documentKey: `${selectedCitation.messageId}:${selectedCitation.chunkIndex}:${sourceDocName}:${pageRange ?? ""}`,
    sourceDocName,
    sourcePdfPath: selectedChunk.metadata.source_pdf_path,
    pageVerified: selectedChunk.metadata.page_verified,
    pageRange,
    pageLabel: getChunkPageLabel(selectedChunk),
    chunkText: selectedChunk.document,
    referenceLabel,
    ...(selectedChunk.metadata.source_kind === "electrical" ? {
      answerEvidenceText: electricalClaimText(
        message.content, selectedChunk.index
      ),
    } : {}),
  };
}

export function formatJson(value?: unknown) {
  if (value === undefined) return "";
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}
