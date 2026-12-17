"""Normalize completed answers without rewriting generated prose."""
import logging
from pathlib import Path
import re

from markdown_it import MarkdownIt


ANSWER_FORMAT = (Path(__file__).resolve().parents[2] / "prompts/answer_format.txt").read_text(encoding="utf-8").strip()
_MARKDOWN = MarkdownIt().enable("table")
_TITLE = r"핵심 답변|근거|권장 조치"
_HEADING = re.compile(rf"(?:#{{1,6}} +({_TITLE})|\*\*({_TITLE})[:：]?\*\*)[:：]?[ \t]*")
_CALLOUT = re.compile(r"> *\[!(SUMMARY|ACTION)\] +(핵심 답변|근거|권장 조치)[ \t]*")
_CITATION = re.compile(r"\[chunk:\d+\]", re.I)


def _format(raw: str) -> str:
    lines = re.split(r"(?<=\n)|(?<=\r)(?!\n)", raw)
    blocks = [t for t in _MARKDOWN.parse(raw) if t.level == 0 and t.map]
    boundary = len(lines)
    for block in reversed(blocks):
        start, end = block.map
        line = lines[start].rstrip("\r\n")
        if block.type == "blockquote_open":
            match = _CALLOUT.fullmatch(line)
            if not match:
                if line.startswith("> [!"):
                    boundary = start
                continue
            title = match[2]
            # Unwrapping must not absorb a separate paragraph outside the quote.
            quoted = lines[start + 1:end]
            separate = quoted and any(s.strip() for s in lines[end:boundary])
            ambiguous = any(not s.startswith(">") or s.startswith("> [!") for s in quoted)
            if separate or ambiguous or (match[1] == "ACTION") != (title == "권장 조치"):
                boundary = start
                continue
            for i in range(start + 1, end):
                lines[i] = re.sub(r"^> ?", "", lines[i])
        elif block.type in {"heading_open", "paragraph_open"}:
            match = _HEADING.fullmatch(line)
            if block.type == "heading_open" and (not match or end != start + 1):
                boundary = start
                continue
            if not match:
                continue
            title = match[1] or match[2]
        else:
            if block.type == "hr":
                boundary = start
            continue
        body = "".join(lines[start + 1:boundary])
        if _CITATION.sub("", body).strip(" \t\r\n,"):
            lines[start] = "### " + title + lines[start][len(line):]
        else:
            lines[start] = ""
        boundary = start
    result = "".join(lines)
    return result.strip("\r\n") if result != raw else raw


def _body(text: str) -> list[str]:
    # Compare whole lines in order, including the citations attached to each one.
    return [re.sub(r"^> ?", "", line) for line in text.splitlines()
            if line.strip() not in {"", ">"} and not _HEADING.fullmatch(line) and not _CALLOUT.fullmatch(line)]


def normalize_answer(raw: str) -> str:
    try:
        result = _format(raw)
        if result != raw and result.strip() and _body(result) == _body(raw):
            return result
    except Exception:
        logging.exception("Answer formatting failed, retaining original answer")
    return raw
