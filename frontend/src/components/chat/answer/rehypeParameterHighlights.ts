import type { Element, Root, Text } from "hast";
import styles from "./answer.module.css";

// 쉼표와 범위 뒤의 숫자는 제목 전체가 파라미터 표기일 때만 함께 강조한다.
export const parameterListTitle = /^Parameter\s+(?:No\.[ \t]*\d+(?:#\d+)?(?:[ \t]*[,~][ \t]*\d+(?:#\d+)?)*|[A-Za-z]+\(No\.[ \t]*\d+#\d+\))$/i;
const parameter = /(?<![\w.])(?:Parameter(?:\s+(?:[A-Za-z]+\(No\.[ \t]*\d+#\d+\)|No\.[ \t]*\d+(?:#\d+)?|\d+)|\(No\.[ \t]*\d+\))|(No\.[ \t]*\d+))(?![\w#%]|\.\d)/gi;
const pairedNumber = /(?<![\w.])Parameter\s+No\.[ \t]*\d+\s*[과와]\s*$/i;

export default function rehypeParameterHighlights() {
  return (root: Root) => {
    function visit(parent: Root | Element, prefix = ""): string {
      parent.children = parent.children.flatMap((node): typeof parent.children => {
        if (node.type === "element") {
          // 강조 태그를 사이에 둔 'Parameter No.1423과 No.1424'도 같은 문맥에서 읽는다.
          if (["strong", "em", "del"].includes(node.tagName)) {
            prefix = visit(node, prefix);
          } else {
            prefix = "";
            if (!["a", "code", "pre", "button", "span"].includes(node.tagName)) visit(node);
          }
        }
        if (node.type !== "text") return [node];

        const before = prefix;
        prefix += node.value;
        const parts: (Text | Element)[] = [];
        let end = 0;
        for (const match of node.value.matchAll(parameter)) {
          if (match[1] && !pairedNumber.test(before + node.value.slice(0, match.index))) continue;
          // 목록 첫머리의 strong은 기존 목록 판정이 텍스트를 직접 읽을 수 있게 유지한다.
          if (parent.type === "element" && parent.tagName === "strong" &&
              parent.children.length === 1 && (match[0] === node.value || parameterListTitle.test(node.value))) {
            parent.properties.className = [styles.parameterLabel];
            return [node];
          }
          if (match.index > end) parts.push({ type: "text", value: node.value.slice(end, match.index) });
          parts.push({
            type: "element", tagName: "span", properties: { className: [styles.parameterLabel] },
            children: [{ type: "text", value: match[0] }],
          });
          end = match.index + match[0].length;
        }
        if (!end) return [node];
        if (end < node.value.length) parts.push({ type: "text", value: node.value.slice(end) });
        return parts;
      });
      return prefix;
    }
    visit(root);
  };
}
