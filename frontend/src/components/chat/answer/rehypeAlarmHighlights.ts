import type { Element, Root, RootContent, Text } from "hast";
import { alarmLabelPattern } from "./remarkAnswerCallouts";
import styles from "./answer.module.css";

const signalCode = String.raw`[A-Z][A-Z0-9_]*\.[A-Z][A-Z0-9_]*`;
const signalName = new RegExp(
  String.raw`(?<=(?:스위치|신호)[ \t]*\(|관련[ \t]+신호는[ \t]+)${signalCode}(?=\)|입니다|[.,\s]|$)` +
  String.raw`|(?<![\w.])${signalCode}(?=[ \t]+신호)`, "g");

function highlight(value: string, className: string): Element {
  return { type: "element", tagName: "span", properties: { className: [className] }, children: [{ type: "text", value }] };
}

function isSplitSignal(value: string, before?: RootContent, after?: RootContent) {
  if ((before && before.type !== "text") || (after && after.type !== "text")) return false;
  // 인접한 텍스트는 판별에만 사용하고 강조 태그 안의 신호명만 감싼다.
  const prefix = before?.value ?? "";
  const context = prefix + value + (after?.value ?? "");
  return [...context.matchAll(signalName)].some(match =>
    match.index === prefix.length && match[0] === value);
}

function highlightMatches(parent: Root | Element, pattern: RegExp, className: string): boolean {
  let found = false;
  parent.children = parent.children.flatMap((node, index, siblings): typeof parent.children => {
    if (node.type === "element" && !["a", "code", "pre", "button", "span"].includes(node.tagName)) {
      const [child] = node.children;
      if (pattern === signalName && (node.tagName === "strong" || node.tagName === "em") &&
          node.children.length === 1 && child.type === "text" &&
          isSplitSignal(child.value, siblings[index - 1], siblings[index + 1])) {
        node.children = [highlight(child.value, className)];
        found = true;
        return [node];
      }
      if (highlightMatches(node, pattern, className)) found = true;
    }
    if (node.type !== "text") return [node];
    const parts: (Text | Element)[] = [];
    let end = 0;
    for (const match of node.value.matchAll(pattern)) {
      found = true;
      if (match.index > end) parts.push({ type: "text", value: node.value.slice(end, match.index) });
      parts.push(highlight(match[0], className));
      end = match.index + match[0].length;
    }
    if (!end) return [node];
    if (end < node.value.length) parts.push({ type: "text", value: node.value.slice(end) });
    return parts;
  });
  return found;
}

export default function rehypeAlarmHighlights() {
  return (root: Root) => {
    // 알람명이 신호명보다 뒤에 나와도 같은 답변 전체에 적용한다.
    if (highlightMatches(root, alarmLabelPattern, styles.alarmLabel)) {
      highlightMatches(root, signalName, styles.alarmSignal);
    }
  };
}
