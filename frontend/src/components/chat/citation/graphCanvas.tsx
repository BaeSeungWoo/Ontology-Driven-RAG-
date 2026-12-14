import { useEffect, useId, useMemo, useRef, useState } from "react";
import type { GraphNode, GraphEdge } from "@/services/knowledgeGraphApi";
import { evidenceLayout, graphLayout, relationPath, type Point } from "./graphLayout";
import styles from "./manualGraph.module.css";

export const kindLabel = { query: "질문", document: "문서", entity: "개체", passage: "본문 발췌", table: "표 발췌" };
const origin = { x: 0, y: 0 };
const colors = { query: "#1b55cf", both: "#c27724", dense: "#247bbd", ppr: "#2e9271", fact: "#a34796", nearby: "#60728f" };

type EvidenceDisplay = {
  nodeBadges: Map<string, string>;
  references: Map<string, number>;
  activeNodes: Set<string>;
  activeEdges: Set<string>;
};

function EvidenceMark({ node, badge, reference, captionWidth, label }: {
  node: GraphNode; badge?: string; reference?: number; captionWidth: number; label: string;
}) {
  const source = node.kind === "table" || node.kind === "passage";
  return <>
    <title>{[label, source && (node.caption || node.content.slice(0, 100))].filter(Boolean).join("\n")}</title>
    <rect x={-34} y={-20} width={68} height={44} fill="transparent" stroke="none" />
    {node.kind === "table" ? <path d="M0 -20 L29 0 L0 20 L-29 0 Z" />
      : node.kind === "entity" ? <circle r={13} />
      : node.kind === "document" ? <path d="M-32 -12 Q-32 -16 -28 -16 H-10 L-5 -10 H28 Q32 -10 32 -6 V11 Q32 15 28 15 H-28 Q-32 15 -32 11 Z" />
      : <rect x={-30} y={-15} width={60} height={30} rx={node.kind === "query" ? 15 : 4} />}
    {node.kind !== "entity" && <text textAnchor="middle" y={node.kind === "document" ? 6 : 4} stroke="none" fill="currentColor">
      {source ? badge : kindLabel[node.kind]}
    </text>}
    <foreignObject x={-captionWidth / 2} y={20} width={captionWidth} height={32} stroke="none">
      {source ? <div className={styles.sourceCaption}>
        <span>{node.kind === "table" ? "표" : "문단"} · {node.pages}</span>
        <span>{reference === undefined ? "참고" : `본문 참조 ${reference}`}</span>
      </div> : <div className={styles.caption} title={node.label}>{node.label}</div>}
    </foreignObject>
  </>;
}

function NodeMark({ node }: { node: GraphNode }) {
  const role = node.kind === "query" ? "query" : node.dense && node.ppr ? "both" : node.dense ? "dense" : node.ppr ? "ppr" : node.fact ? "fact" : "nearby";
  const fill = role === "query" ? colors.query : `color-mix(in srgb, ${colors[role]} 28%, white)`;
  const ranks = [node.dense_rank && `D${node.dense_rank}`, node.ppr_rank && `G${node.ppr_rank}`].filter(Boolean).join("/");
  return <>
    <title>{node.label}</title>
    {node.kind === "table" ? <path d="M0 -20 L27 0 L0 20 L-27 0 Z" fill={fill} />
      : node.kind === "entity" ? <circle r={node.fact ? 14 : 9} fill={fill} />
      : <rect x={-30} y={-15} width={60} height={30} rx={node.kind === "query" ? 15 : 4} fill={fill} />}
    {node.kind !== "entity" && <text textAnchor="middle" y={4} stroke="none" fill={role === "query" ? "white" : "currentColor"}>{role === "query" ? "질문" : ranks || "주변"}</text>}
    {(node.kind !== "entity" || node.fact) && <foreignObject x={-64} y={21} width={128} height={32} stroke="none">
      <div className={styles.caption} title={node.label}>{node.label}</div>
    </foreignObject>}
  </>;
}

type Camera = { zoom: number; pan: Point };
function zoomAt(camera: Camera, point: Point, factor: number, max: number): Camera {
  const zoom = Math.max(1, Math.min(max, camera.zoom * factor));
  const scale = zoom / camera.zoom;
  return { zoom, pan: { x: point.x - (point.x - camera.pan.x) * scale, y: point.y - (point.y - camera.pan.y) * scale } };
}

export default function GraphCanvas({ nodes, edges, selected, onSelect, view, counts, evidence }: {
  nodes: GraphNode[]; edges: GraphEdge[]; selected: string; view: string; counts?: string;
  onSelect?: (id: string) => void; evidence?: EvidenceDisplay;
}) {
  const svg = useRef<SVGSVGElement>(null);
  const arrow = useId();
  const [size, setSize] = useState({ width: 740, height: 320 });
  const [{ zoom, pan }, setCamera] = useState<Camera>({ zoom: 1, pan: origin });
  const [dragged, setDragged] = useState<Record<string, Point>>({});
  const drag = useRef<{ start: Point; id?: string; initial: Point; moved: boolean } | null>(null);
  const { width, height } = size;
  const preview = !onSelect;
  const isEvidence = !!evidence;
  const layout = useMemo(() => isEvidence ? evidenceLayout(nodes, edges, width, height)
    : { ...graphLayout(nodes, edges, width, height, preview), captionWidth: 128 },
    [nodes, edges, width, height, preview, isEvidence]);
  const { positions, fit, previewHeight, captionWidth } = layout;
  const relationLanes = useMemo(() => {
    const pairs = new Map<string, GraphEdge[]>();
    if (isEvidence) for (const edge of edges) {
      if (edge.kind !== "relation") continue;
      const pair = JSON.stringify([edge.source, edge.target].sort());
      const group = pairs.get(pair) ?? [];
      group.push(edge);
      pairs.set(pair, group);
    }
    const lanes = new Map<string, number>();
    for (const group of pairs.values()) group.forEach((edge, index) => {
      const lane = index - (group.length - 1) / 2;
      lanes.set(edge.id, edge.source === edge.target ? index : edge.source < edge.target ? lane : -lane);
    });
    return lanes;
  }, [edges, isEvidence]);
  const point = (id: string) => dragged[id] ?? positions.get(id)!;
  const obstacles = isEvidence ? nodes.map(node => {
    const { x, y } = point(node.id);
    // The SVG hit area and caption occupy these bounds even when the displayed text is short.
    const halfWidth = Math.max(34, captionWidth / 2);
    return { left: x - halfWidth, right: x + halfWidth, top: y - 21, bottom: y + 52 };
  }) : [];
  useEffect(() => {
    const element = svg.current!;
    const observer = new ResizeObserver(() => {
      const { width, height } = element.getBoundingClientRect();
      if (width && height) setSize({ width, height });
    });
    observer.observe(element);
    function wheel(event: WheelEvent) {
      event.preventDefault();
      if (!event.deltaY) return;
      const box = element.getBoundingClientRect();
      const at = { x: event.clientX - box.left - box.width / 2, y: event.clientY - box.top - box.height / 2 };
      setCamera(camera => zoomAt(camera, at, event.deltaY < 0 ? 1.12 : 1 / 1.12, 3 / fit));
    }
    element.addEventListener("wheel", wheel, { passive: false });
    return () => { observer.disconnect(); element.removeEventListener("wheel", wheel); };
  }, [fit]);
  const neighbors = new Set([selected]);
  for (const e of edges) {
    if (e.source === selected) neighbors.add(e.target);
    if (e.target === selected) neighbors.add(e.source);
  }
  const nodeSelected = !evidence && positions.has(selected);
  const drawnEdges = evidence ? [
    ...edges.filter(edge => !evidence.activeEdges.has(edge.id)),
    ...edges.filter(edge => evidence.activeEdges.has(edge.id)),
  ] : edges;
  function resetView() {
    setCamera({ zoom: 1, pan: origin });
    setDragged({});
    onSelect?.("");
  }
  return <>
    <svg ref={svg} className={`${styles.canvas} ${evidence ? styles.evidenceCanvas : ""}`} style={preview ? { height: previewHeight } : undefined}
      viewBox={`0 0 ${width} ${height}`} role={onSelect ? "group" : "img"} aria-label={evidence ? "I 경로 근거 그래프" : "매뉴얼 검색 그래프"}
      onPointerDown={event => {
        if (event.button !== 0) return;
        const target = event.target as Element;
        if (onSelect && target.closest("[data-relation]")) return;
        const id = onSelect ? target.closest("[data-node]")?.getAttribute("data-node") ?? undefined : undefined;
        event.currentTarget.setPointerCapture(event.pointerId);
        drag.current = { start: { x: event.clientX, y: event.clientY }, id, initial: id ? point(id) : pan, moved: false };
      }}
      onPointerMove={event => {
        const active = drag.current;
        if (!active) return;
        const dx = event.clientX - active.start.x, dy = event.clientY - active.start.y;
        if (!active.moved && Math.hypot(dx, dy) < 4) return;
        active.moved = true;
        if (active.id) setDragged(old => ({ ...old, [active.id!]: { x: active.initial.x + dx / (fit * zoom), y: active.initial.y + dy / (fit * zoom) } }));
        else setCamera({ zoom, pan: { x: active.initial.x + dx, y: active.initial.y + dy } });
      }}
      onPointerUp={() => {
        if (drag.current?.id && !drag.current.moved) onSelect?.(drag.current.id);
        drag.current = null;
      }} onLostPointerCapture={() => { drag.current = null; }}>
      <defs><marker id={arrow} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0 0 L10 5 L0 10 Z" fill={evidence ? "context-stroke" : colors.fact} /></marker></defs>
      <g transform={`translate(${width / 2 + pan.x} ${height / 2 + pan.y}) scale(${fit * zoom})`}>
        {drawnEdges.map(edge => {
          const a = point(edge.source), b = point(edge.target);
          const relation = edge.kind === "relation";
          const active = evidence?.activeEdges.has(edge.id);
          if (relation && evidence) {
            const fullLabel = edge.label ?? "";
            const translation = edge.labelKo === fullLabel ? undefined : edge.labelKo;
            const labelLimit = width < 640 ? 18 : 32;
            const lines = (translation ? [translation, fullLabel] : [fullLabel]).map(line => {
              const letters = Array.from(line);
              return letters.length > labelLimit ? letters.slice(0, labelLimit - 1).join("") + "…" : line;
            });
            const labelWidth = Math.max(...lines.map(line => Array.from(line).reduce((w, c) => w + (c.charCodeAt(0) > 127 ? 11 : 6), 0)));
            const bounds = { left: -width / (fit * 2), right: width / (fit * 2), top: -height / (fit * 2), bottom: height / (fit * 2) };
            const { path, label } = relationPath(a, b, relationLanes.get(edge.id) ?? 0, edge.source === edge.target, { obstacles, labelWidth, bounds, bilingual: !!translation });
            const source = nodes.find(node => node.id === edge.source)?.label;
            const target = nodes.find(node => node.id === edge.target)?.label;
            const name = `${source} ${fullLabel} ${target}${translation ? ` (한국어 관계명 ${translation})` : ""}`;
            return <g key={edge.id} data-edge={edge.id} data-active={active} data-relation role="button" tabIndex={0}
              className={styles.evidenceRelation} aria-pressed={selected === edge.id} aria-label={name}
              onClick={() => onSelect?.(edge.id)} onKeyDown={event => {
                if (event.key === "Enter" || event.key === " ") { event.preventDefault(); onSelect?.(edge.id); }
              }}>
              <title>{name}</title>
              <path d={path} fill="none" stroke="transparent" strokeWidth={14} />
              <path d={path} fill="none" stroke={active ? "var(--evidence-relation)" : "#a3aab4"} strokeWidth={2} markerEnd={`url(#${arrow})`} />
              <text x={label.x} y={label.y} textAnchor="middle">{lines.map((line, i) =>
                <tspan key={i} x={label.x} dy={i ? 13 : 0}>{line}</tspan>)}</text>
            </g>;
          }
          const distance = Math.hypot(b.x - a.x, b.y - a.y) || 1;
          const offset = relation ? 16 / distance : 0;
          return <g key={edge.id} data-edge={isEvidence ? edge.id : undefined} data-active={active}
            opacity={nodeSelected && edge.source !== selected && edge.target !== selected ? 0.15 : 1}>
            <line x1={a.x} y1={a.y} x2={b.x - (b.x - a.x) * offset} y2={b.y - (b.y - a.y) * offset}
              stroke={isEvidence ? active ? "var(--evidence-link)" : "var(--evidence-muted-link)" : relation ? colors.fact : "#cfd9e8"}
              strokeDasharray={["document", "direct", "fact_match"].includes(edge.kind) ? "5 5" : undefined}
              strokeWidth={isEvidence ? 1.6 : relation ? 2 : 1.2} markerEnd={relation ? `url(#${arrow})` : undefined}
              data-relation={relation || undefined} onClick={relation && onSelect ? () => onSelect(edge.id) : undefined} />
            {relation && view === "triple" && <text x={(a.x+b.x)/2} y={(a.y+b.y)/2} textAnchor="middle">{edge.label}</text>}
          </g>;
        })}
        {nodes.map(node => {
          const { x, y } = point(node.id);
          const source = evidence && (node.kind === "table" || node.kind === "passage");
          const active = evidence?.activeNodes.has(node.id);
          const badge = evidence?.nodeBadges.get(node.id);
          const reference = evidence?.references.get(node.id);
          const label = source ? [badge, node.kind === "table" ? "표" : "문단", node.document, node.pages,
            reference === undefined ? "참고" : `본문 참조 ${reference}`].filter(Boolean).join(" ")
            : `${kindLabel[node.kind]} ${node.label}`;
          return <g key={node.id} data-node={node.id} data-kind={isEvidence ? node.kind : undefined} data-active={active}
            role={onSelect ? "button" : undefined} tabIndex={onSelect ? 0 : undefined} aria-label={label} aria-pressed={isEvidence ? node.id === selected : undefined}
            onClick={event => { if (evidence && event.detail === 0) onSelect?.(node.id); }}
            onKeyDown={event => { if (onSelect && (event.key === "Enter" || event.key === " ")) { event.preventDefault(); onSelect(node.id); } }}
            transform={`translate(${x} ${y})`} opacity={nodeSelected && !neighbors.has(node.id) ? 0.24 : 1}
            stroke={isEvidence ? "var(--node-border)" : node.id === selected ? "currentColor" : "#cfd9e8"}
            fill={isEvidence ? "var(--node-fill)" : undefined} strokeWidth={isEvidence ? 1.6 : node.id === selected ? 3 : 1}>
            {evidence ? <EvidenceMark node={node} badge={badge} reference={reference} label={label} captionWidth={captionWidth} />
              : <NodeMark node={node} />}
          </g>;
        })}
      </g>
    </svg>
    <div className={`${styles.bar} ${evidence ? styles.evidenceBar : ""}`}>{counts && <small>{counts}</small>}<div className={styles.zoom} role="group" aria-label="그래프 확대 및 축소">
      <button aria-label="축소" disabled={zoom <= 1} onClick={() => setCamera(c => zoomAt(c, origin, 1 / 1.12, 3 / fit))}>−</button>
      <output>{Math.round(100 * zoom)}%</output>
      <button aria-label="확대" disabled={fit * zoom >= 3} onClick={() => setCamera(c => zoomAt(c, origin, 1.12, 3 / fit))}>+</button>
      <button aria-label="초기 화면으로 복원" onClick={resetView}>{onSelect && !evidence ? "초기 화면으로 복원" : "초기화"}</button>
    </div></div>
  </>;
}
