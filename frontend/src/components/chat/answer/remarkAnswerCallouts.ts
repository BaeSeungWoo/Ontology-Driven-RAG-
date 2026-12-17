import type { Root, RootContent, Paragraph, Blockquote, List, Nodes } from "mdast";

const labels: Record<string, "summary" | "action" | "evidence"> = {
  "핵심 요약": "summary",
  "핵심 답변": "summary",
  "근거": "evidence",
  "권장 조치": "action",
  "관리 관점 권고 액션": "action",
};

function textOf(node: { value?: string; children?: unknown[] }): string {
  return node.value ?? (node.children ?? []).map(child => textOf(child as Parameters<typeof textOf>[0])).join("");
}

function hasBody(node: Nodes): boolean {
  if (node.type === "image" || node.type === "imageReference") return true;
  if ("children" in node) return node.children.some(hasBody);
  return "value" in node && !!node.value.trim();
}

function sectionLabel(node: RootContent) {
  if (node.type === "heading") return { title: textOf(node).trim().replace(/[:：]$/, ""), body: [] };
  if (node.type !== "paragraph") return null;
  const children = node.children.filter(child => child.type !== "text" || child.value.trim());
  if (children[0]?.type === "strong") {
    const title = textOf(children[0]).trim().replace(/[:：]$/, "");
    const body = children.slice(1);
    if (body[0]?.type === "text") body[0] = { ...body[0], value: body[0].value.replace(/^\s*[:：]?\s*/, "") };
    const content = body.filter(child => child.type !== "text" || child.value.trim());
    if (labels[title]) return { title, body: content };
  }
  const title = textOf(node).trim().replace(/[:：]$/, "");
  return labels[title] ? { title, body: [] } : null;
}

function explicitSnippet(node: RootContent): Blockquote | null {
  if (node.type !== "blockquote" || node.children[0]?.type !== "paragraph") return null;
  const [first, ...rest] = node.children;
  const children = first.children.filter(child => child.type !== "text" || child.value.length);
  const marker = children[0];
  if (marker?.type !== "text") return null;
  const match = marker.value.match(/^\[!(SUMMARY|ACTION)\][ \t]*([^\n]*)(?:\n|$)/);
  if (!match) return null;
  const title = match[2].trim() || (match[1] === "ACTION" ? "실행 안내" : "핵심 내용");
  const kind = match[1] === "ACTION" ? "action" : title === "근거" ? "evidence" : "summary";
  const body = [{ ...marker, value: marker.value.slice(match[0].length) }, ...children.slice(1)];
  return {
    ...node,
    data: { hName: "section", hProperties: { "data-callout-kind": kind, "data-callout-title": title } },
    children: [
      ...(body.some(child => child.type !== "text" || child.value.trim()) ? [{ ...first, children: body }] : []),
      ...rest,
    ],
  };
}

function citationOnly(node: RootContent) {
  return node.type === "paragraph" && node.children.every(child =>
    (child.type === "text" && !child.value.trim()) ||
    (child.type === "link" && /^#chunk-\d+$/.test(child.url))
  );
}

function highlightSections(nodes: RootContent[]): RootContent[] {
  // Respect authored callouts and never add a second layer of emphasis.
  if (nodes.some(node => node.type === "blockquote")) return nodes;
  const result: RootContent[] = [];
  function wrap(title: string, kind: "summary" | "action", body: Paragraph | List) {
    result.push({
      type: "blockquote",
      data: { hName: "section", hProperties: { "data-callout-kind": kind, "data-callout-title": title } },
      children: [body],
    });
  }
  for (const [index, node] of nodes.entries()) {
    const previous = result.at(-1);
    if ((node.type === "list" || node.type === "paragraph") && (previous?.type === "heading" || previous?.type === "paragraph")) {
      const intro = textOf(previous).trim();
      const plainTitle = previous.children.every(child => child.type === "text" ||
        (child.type === "strong" && child.children.every(part => part.type === "text")));
      const cause = /^(?:알람 )?발생 원인[:：]?$/.test(intro);
      const action = node.type === "list" && /^(?:[가-힣A-Za-z0-9]+ ){0,3}(?:점검 항목|(?:점검|조치|해결|청소|작업|복귀|설정) (?:방법|절차|순서))[:：]?$/.test(intro);
      if (plainTitle && (cause || action) && hasBody(node) && !citationOnly(node)) {
        result.pop();
        wrap(intro, cause ? "summary" : "action", node);
        continue;
      }
      const lead = intro.match(/((?:점검|작업|복귀|조치) 절차)(?:는 다음과 같습니다[:：.]|를 따르세요\.)$/);
      if (node.type === "list" && node.ordered && lead && hasBody(node)) {
        wrap(lead[1], "action", node);
        continue;
      }
    }
    if (index === 0 && node.type === "paragraph") {
      const line = node.children.findIndex(child => child.type === "break");
      const first = line < 0 ? node.children : node.children.slice(0, line);
      const rest = line < 0 ? [] : node.children.slice(line + 1);
      const followUp = rest.some(hasBody) || nodes.some(next => next.type === "list" || next.type === "heading");
      if (followUp && /알람[^.]*발생합니다\.$|발생하는 알람입니다\.(?: [^.]+해야 합니다\.)?$/.test(textOf({ children: first }).trim())) {
        wrap("핵심 답변", "summary", { ...node, children: first });
        if (rest.length) result.push({ ...node, children: rest });
        continue;
      }
    }
    result.push(node);
  }
  return result;
}

export default function remarkAnswerCallouts({ auto = true } = {}) {
  return (tree: Root) => {
    const result: RootContent[] = [];
    let active: Blockquote | null = null;
    function finish() {
      if (active && hasBody(active)) result.push(active);
      active = null;
    }
    for (const node of tree.children) {
      const snippet = explicitSnippet(node);
      if (snippet) {
        finish();
        // Only a title without quoted content can claim the following blocks.
        if (hasBody(snippet)) result.push(snippet);
        else active = snippet;
        continue;
      }
      const label = sectionLabel(node);
      const kind = label && labels[label.title];
      if (label || node.type === "heading" || node.type === "thematicBreak" || citationOnly(node)) finish();
      if (label && kind) {
        active = {
          type: "blockquote",
          data: { hName: "section", hProperties: { "data-callout-kind": kind, "data-callout-title": label.title } },
          children: label.body.length ? [{ type: "paragraph", children: label.body } as Paragraph] : [],
        };
        if (label.body.length) finish();
      } else if (active) {
        active.children.push(node as Blockquote["children"][number]);
      } else {
        result.push(node);
      }
    }
    finish();
    tree.children = auto ? highlightSections(result) : result;
  };
}
