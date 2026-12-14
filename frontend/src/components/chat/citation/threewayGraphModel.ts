import type { GraphEdge, GraphNode } from "@/services/knowledgeGraphApi";
import type { ChatChunk, MessageItem } from "@/types/chatApi";
import { getChunkPageLabel, getMessageReferenceItems } from "./citationUtils";

type EvidencePath = { source: string; nodes: string[]; edges: string[] };

// Older messages contain only the indexed predicate. Match whole phrases to preserve their meaning.
const koreanPredicates = new Map(Object.entries({
  "has initial speed limit": "초기 속도 제한값",
  defines: "정의함",
  includes: "포함함",
  contains: "포함함",
  uses: "사용함",
  "is part of": "일부임",
  "applies to": "적용됨",
  "is related to": "관련됨",
  requires: "필요로 함",
  "is associated with": "연관됨",
  "corresponds to": "대응함",
  describes: "설명함",
  controls: "제어함",
}));

export function buildThreewayGraph(message: MessageItem, question: string, translations?: ReadonlyMap<string, string | null>) {
  const metadata = message.metadata;
  const chunks = metadata?.chunks?.length ? metadata.chunks : metadata?.used_chunks ?? [];
  const bodyReferences = new Map(getMessageReferenceItems(message).map(ref => [ref.chunkIndex, ref.label]));
  const nodes = new Map<string, GraphNode>();
  const edges = new Map<string, GraphEdge>();
  const sources = new Map<string, ChatChunk>();
  const nodeBadges = new Map<string, string>();
  const references = new Map<string, number>();
  const sourcePaths = new Map<string, EvidencePath>();
  const relations = new Map<string, { index: number; predicate: string; label: string; labelKo?: string; sources: Set<string> }>();
  nodes.set("question", { id: "question", kind: "query", label: question || "질문 원문 미기록", content: question });

  for (const chunk of chunks) {
    if (chunk.threeway_branch !== "I") continue;
    const source = `source:${chunk.index}`;
    const name = chunk.metadata.source_doc_name;
    const docName = typeof name === "string" ? name.trim() : "";
    const docLabel = docName || "문서명 미기록";
    const doc = docName ? `document:${docName}` : `unknown-document:${chunk.index}`;
    nodes.set(doc, { id: doc, kind: "document", label: docLabel, document: docLabel, content: docLabel });
    const kind = chunk.metadata.container_type === "tables" ? "table" : "passage";
    const title = chunk.metadata.section_title;
    nodes.set(source, { id: source, kind, label: docLabel, document: docLabel, pages: getChunkPageLabel(chunk) ?? "쪽수 미기록",
      caption: typeof title === "string" ? title.trim() : undefined, content: chunk.document });
    sources.set(source, chunk);
    nodeBadges.set(source, `I ${chunk.index}`);
    const reference = bodyReferences.get(chunk.index);
    if (reference !== undefined) references.set(source, reference);

    const docLink = `question:${doc}`;
    const sourceLink = `contains:${source}`;
    edges.set(docLink, { id: docLink, kind: "document", source: "question", target: doc });
    edges.set(sourceLink, { id: sourceLink, kind: "contains", source: doc, target: source });
    sourcePaths.set(source, { source, nodes: ["question", doc, source], edges: [docLink, sourceLink] });
  }

  const paths = [...sourcePaths.values()];
  for (const [index, fact] of (metadata?.threeway_i_relations ?? []).entries()) {
    const relation = `relation:${index}`;
    const subject = `entity:${fact.subject}`;
    const object = `entity:${fact.object}`;
    const support = new Set<string>();
    for (const chunkIndex of fact.chunk_indices) {
      const source = `source:${chunkIndex}`;
      const prefix = sourcePaths.get(source);
      if (!prefix || nodes.get(source)?.kind !== "passage" || support.has(source)) continue;
      support.add(source);
      const provenance = `provenance:${source}:${subject}`;
      edges.set(provenance, { id: provenance, kind: "provenance", source, target: subject });
      paths.push({ source, nodes: [...prefix.nodes, subject, object], edges: [...prefix.edges, provenance, relation] });
    }
    if (!support.size) continue;
    nodes.set(subject, { id: subject, kind: "entity", label: fact.subject, content: fact.subject, fact: true });
    nodes.set(object, { id: object, kind: "entity", label: fact.object, content: fact.object, fact: true });
    const original = fact.predicate.trim();
    const korean = fact.predicate_ko?.trim() || koreanPredicates.get(original.toLowerCase().replace(/\s+/g, " "))
      || (/\p{Script=Hangul}/u.test(original) && !/\p{Script=Latin}/u.test(original) ? original : translations?.get(original) || undefined);
    edges.set(relation, { id: relation, kind: "relation", source: subject, target: object, label: original, labelKo: korean });
    relations.set(relation, { index, predicate: original, label: `${fact.subject} → ${original} → ${fact.object}`,
      labelKo: korean && `${fact.subject} → ${korean} → ${fact.object}`, sources: support });
  }
  return { nodes: [...nodes.values()], edges: [...edges.values()], sources, nodeBadges, references,
    citedSources: new Set(references.keys()), paths, relations };
}

export function graphFocus(graph: ReturnType<typeof buildThreewayGraph>, selection: string) {
  const nodes = new Set(["question"]);
  const edges = new Set<string>();
  const overview = !selection || selection === "question";
  // Complete paths keep a shared document or entity from highlighting an unrelated source.
  for (const path of graph.paths) {
    const active = overview ? graph.citedSources.has(path.source)
      : path.nodes.includes(selection) || path.edges.includes(selection);
    if (!active) continue;
    for (const id of path.nodes) nodes.add(id);
    for (const id of path.edges) edges.add(id);
  }
  return { nodes, edges };
}
