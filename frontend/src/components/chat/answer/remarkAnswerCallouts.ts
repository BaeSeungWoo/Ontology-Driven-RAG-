import type { Root, RootContent, Paragraph, Heading, Blockquote, List, Nodes } from "mdast";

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

export const alarmLabelPattern = /알람[ \t]+\d+(?:[ \t]+[A-Z][A-Z0-9]*(?:[ -][A-Z0-9]+)*(?=[가-힣,.:\s]|$)|(?=[은는이가을를,.:\s]|$))/g;
const alarmActionTitle = /^조치(?: 방법은|는) 다음과 같습니다[:：.]$/;

function containsAlarm(node: Nodes): boolean {
  if (node.type === "text") return node.value.search(alarmLabelPattern) !== -1;
  if (node.type === "link" || node.type === "linkReference") return false;
  return "children" in node && node.children.some(containsAlarm);
}

function isPlainTitle(node: Paragraph | Heading) {
  return node.children.every(child => child.type === "text" ||
    (child.type === "strong" && child.children.every(part => part.type === "text")));
}

function highlightSections(nodes: RootContent[], alarm: boolean): RootContent[] {
  // Respect authored callouts and never add a second layer of emphasis.
  if (nodes.some(node => node.type === "blockquote")) return nodes;
  const result: RootContent[] = [];
  const hasAlarm = alarm && nodes.some(containsAlarm);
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
      const plainTitle = isPlainTitle(previous);
      const cause = /^(?:알람 )?발생 원인[:：]?$/.test(intro);
      const action = node.type === "list" && /^(?:[가-힣A-Za-z0-9]+ ){0,3}(?:점검 항목|(?:점검|조치|해결|청소|작업|복귀|설정) (?:방법|절차|순서))[:：]?$/.test(intro);
      const alarmAction = hasAlarm && node.type === "list" && node.ordered && alarmActionTitle.test(intro);
      if (plainTitle && (cause || action || alarmAction) && hasBody(node) && !citationOnly(node)) {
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
    // 설명과 조치 안내가 한 문단에 있으면 번호 목록 직전의 안내 줄만 분리한다.
    const next = nodes[index + 1];
    if (hasAlarm && node.type === "paragraph" && next?.type === "list" && next.ordered) {
      const line = node.children.findLastIndex(child => child.type === "break");
      if (line >= 0) {
        const title = { ...node, children: node.children.slice(line + 1) };
        if (alarmActionTitle.test(textOf(title).trim())) {
          result.push({ ...node, children: node.children.slice(0, line) }, title);
          continue;
        }
      }
    }
    if (index === 0 && node.type === "paragraph") {
      const line = node.children.findIndex(child => child.type === "break");
      const first = line < 0 ? node.children : node.children.slice(0, line);
      const rest = line < 0 ? [] : node.children.slice(line + 1);
      const followUp = rest.some(hasBody) || nodes.some(next => next.type === "list" || next.type === "heading");
      const firstText = textOf({ children: first }).trim();
      const numberedAlarm = alarm && /^알람\s+\d+\s+/.test(firstText);
      const alarmMatch = /알람[^.]*발생합니다\.$|발생하는 알람입니다\.(?: [^.]+해야 합니다\.)?$/.test(firstText);
      // APRS.M 같은 신호명 안의 마침표는 문장의 끝이 아니다.
      if (followUp && (alarmMatch || (numberedAlarm && firstText.endsWith("발생합니다.")))) {
        const description = { ...node, children: first };
        if (alarm) result.push(description);
        else wrap("핵심 답변", "summary", description);
        if (rest.length) result.push({ ...node, children: rest });
        continue;
      }
    }
    result.push(node);
  }
  return result;
}

function warningBody(node: Paragraph): Paragraph | undefined {
  const [first, ...rest] = node.children;
  // **주의사항**: 과 **주의사항:** 모두 제목만 제거하고 본문의 Markdown은 보존한다.
  if (first?.type === "strong") {
    const title = textOf(first).trim();
    if (!/^주의(?:사항)?\s*[:：]?$/.test(title)) return;
    const next = rest[0];
    if (!/[:：]$/.test(title) && !(next?.type === "text" && /^\s*[:：]/.test(next.value))) return;
    if (next?.type === "text") rest[0] = { ...next, value: next.value.replace(/^\s*[:：]?[ \t]*/, "") };
    return { ...node, children: rest };
  }
  if (first?.type !== "text") return;
  const prefix = first.value.match(/^\s*주의(?:사항)?\s*[:：][ \t]*/);
  if (prefix) return { ...node, children: [{ ...first, value: first.value.slice(prefix[0].length) }, ...rest] };
  if (!/^\s*※/.test(first.value)) return;
  const text = textOf(node);
  if (/주의해야\s*합니다|주의하세요|주의하십시오/.test(text) ||
      (/에서만\s*가능/.test(text) && /취소해야\s*합니다/.test(text))) return node;
}

function warningListTitle(previous?: RootContent) {
  if (previous?.type !== "paragraph" && previous?.type !== "heading") return "";
  if (!isPlainTitle(previous)) return "";
  const title = textOf(previous).trim();
  const bold = previous.children.length === 1 && previous.children[0].type === "strong";
  if (previous.type === "paragraph" && !bold && !/[:：]$/.test(title)) return "";
  return title.replace(/[:：]$/, "").trimEnd();
}

function matchesWarningCondition(title: string, body: string) {
  return (/속도\s*제한$/.test(title) && /이내로\s*제한/.test(body)) ||
    (/이송\s*가능\s*조건$/.test(title) && /수행해야\s*합니다/.test(body));
}

function isWarningItem(node: Paragraph, listTitle: string) {
  const warning = warningBody(node);
  if (warning) return hasBody(warning);
  const [first, ...rest] = node.children;
  if (first?.type === "strong") {
    const title = textOf(first).trim().replace(/[:：]$/, "");
    if (matchesWarningCondition(title, textOf({ children: rest }))) return true;
  }
  return !!listTitle && matchesWarningCondition(listTitle, textOf(node));
}

function warningCallout(node: Paragraph): Blockquote | undefined {
  const body = warningBody(node);
  if (!body || !hasBody(body)) return;
  return {
    type: "blockquote",
    data: { hName: "section", hProperties: { "data-callout-kind": "warning", "data-callout-title": "주의사항" } },
    children: [body],
  };
}

const parameterListTitle = /^Parameter\s+(?:No\.[ \t]*\d+(?:#\d+)?(?:[ \t]*[,~][ \t]*\d+(?:#\d+)?)*|[A-Za-z]+\(No\.[ \t]*\d+#\d+\))$/i;

function detachParameterWarning(list: List) {
  const item = list.children.at(-1);
  const paragraph = item?.children[0];
  if (item?.children.length !== 1 || paragraph?.type !== "paragraph") return;
  const [title] = paragraph.children;
  if (title?.type !== "strong" || !parameterListTitle.test(textOf(title).trim())) return;

  // 빈 줄이 없으면 마지막 항목에 Markdown 줄바꿈(break) 또는 일반 개행으로 이어진다.
  for (const [index, child] of paragraph.children.entries()) {
    const newline = child.type === "text" ? child.value.indexOf("\n") : -1;
    if (child.type !== "break" && newline < 0) continue;
    const tail = paragraph.children.slice(index + 1);
    if (child.type === "text" && newline < child.value.length - 1) {
      tail.unshift({ ...child, value: child.value.slice(newline + 1) });
    }
    const warning = warningCallout({ type: "paragraph", children: tail });
    if (!warning) continue;
    paragraph.children = paragraph.children.slice(0, index);
    if (child.type === "text" && newline > 0) paragraph.children.push({ ...child, value: child.value.slice(0, newline) });
    return warning;
  }
}

function highlightWarning(node: RootContent, previous?: RootContent): RootContent | RootContent[] {
  if (node.type === "list") {
    const warning = detachParameterWarning(node);
    const listTitle = warningListTitle(previous);
    // 목록을 나누지 않고 해당 항목에만 표시해 순서와 번호를 유지한다.
    for (const item of node.children) {
      const [body] = item.children;
      if (item.children.length !== 1 || body.type !== "paragraph" || !isWarningItem(body, listTitle)) continue;
      item.data ??= {};
      item.data.hProperties = { ...item.data.hProperties, "data-warning-item": "true" };
    }
    return warning ? [node, warning] : node;
  }
  return node.type === "paragraph" ? warningCallout(node) ?? node : node;
}

export default function remarkAnswerCallouts({ auto = true, warning = false, alarm = false } = {}) {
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
    const sections = auto ? highlightSections(result, alarm) : result;
    tree.children = auto && warning
      ? sections.flatMap((node, index) => highlightWarning(node, sections[index - 1]))
      : sections;
  };
}
