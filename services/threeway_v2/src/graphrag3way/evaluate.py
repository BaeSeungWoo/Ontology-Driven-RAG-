"""QA evaluation with an LLM grader (correct / partial / incorrect).

The grader prompt is the one used for every recorded number in the README, so results
stay comparable. Fusion answers are graded on their citation-free text (`answer_clean`).
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from . import timing

GRADER_SYSTEM = (
    "You compare a predicted answer with a gold answer for a FANUC CNC manual QA. "
    "Reply with strict JSON containing one of these labels: "
    "'correct', 'partial', 'incorrect'. "
    "'correct' = predicted contains the gold fact / value, no contradiction. "
    "'partial' = related but missing key detail or partially wrong. "
    "'incorrect' = wrong, off-topic, or hallucinated.")

GRADER_TEMPLATE = """Question: {q}

Gold answer: {gold}

Predicted answer: {pred}

Return JSON: {{"label": "correct" | "partial" | "incorrect", "reason": "<one short phrase>"}}"""

LABELS = ("correct", "partial", "incorrect")


def _json(text: str):
    try:
        return json.loads(text)
    except Exception:
        m = re.search(r"\{.*\}", text, re.DOTALL)
        try:
            return json.loads(m.group(0)) if m else None
        except Exception:
            return None


def grade(chat, question: str, gold: str, pred: str) -> str:
    text = chat(GRADER_SYSTEM, GRADER_TEMPLATE.format(q=question, gold=gold, pred=pred),
                max_tokens=120).strip()
    obj = _json(text)
    if obj and "label" in obj:
        return obj["label"] if obj["label"] in LABELS else "incorrect"
    low = text.lower()   # unparsable reply: keyword fallback
    return ("correct" if "correct" in low and "incorrect" not in low
            else "partial" if "partial" in low else "incorrect")


def summarize(rows: list[dict], modes: list[str]) -> dict:
    n = len(rows) or 1
    out = {}
    for m in modes:
        labels = [r.get(m, {}).get("label", "incorrect") for r in rows]
        c, p = labels.count("correct"), labels.count("partial")
        out[m] = {"n": len(rows), "correct": c, "partial": p,
                  "correct_pct": round(100 * c / n, 1), "soft_pct": round(100 * (c + p / 2) / n, 1),
                  "errors": sum("error" in r.get(m, {}) for r in rows),
                  "branch_failed": sum(bool(r.get(m, {}).get("branch_failed")) for r in rows)}
        if m.startswith("fusion") and m != "fusion_draft":   # how often each branch was cited
            usage: dict[str, int] = {}
            for r in rows:
                for lab in r.get(m, {}).get("used_sources", []):
                    usage[lab] = usage.get(lab, 0) + 1
            out[m]["source_usage"] = usage
    return out


def _brief(item: dict) -> dict:
    """What an evidence item points at (for retrieval-hit analysis), without its text."""
    out = {"branch": item.get("branch"), "type": item["type"], "id": item["id"], "score": round(item["score"], 4)}
    if item["type"] == "passage":
        out["chunk"] = int(item["content"].split(":", 1)[0])   # passage text is "<chunk index>:<text>"
    elif item["type"] == "figure_page":                        # [C]: the page and the chunk / table text it handed over
        out["page"], out["text"] = item["id"], item["content"]
    return out


def evaluate(generator, chat, questions: list[dict], modes: list[str], top_k: int,
             out: Path, resume: bool = False, seed_type: str = "text", keep_sources: bool = False) -> dict:
    rows = json.loads(out.read_text())["rows"] if resume and out.exists() else []
    done = {r["id"] for r in rows}
    t0 = time.time()

    def save():
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"summary": {**summarize(rows, modes), "modes": modes, "top_k": top_k,
                                               "elapsed_sec": round(time.time() - t0, 1)},
                                   "rows": rows}, ensure_ascii=False, indent=1))

    for i, q in enumerate(questions, 1):
        if q["id"] in done:
            continue
        rec = {"id": q["id"], "question": q["question"], "gold": q["answer"],
               "type": q.get("question_type", "")}
        for mode in modes:
            timing.take()
            try:
                res = generator.answer(q["question"], mode, top_k,
                                       seed_type if mode == "integrated" else None)
                pred = res.get("answer_clean") or res.get("answer", "")
                rec[mode] = {"answer": res.get("answer", ""), "graded_on": pred,
                             "used_sources": res.get("used_sources", []),
                             "retrieved": res.get("retrieved", {}),
                             **({"branch_failed": res["branch_failed"]} if res.get("branch_failed") else {}),
                             **({"drafts": res["drafts"]} if "drafts" in res else {}),
                             **({"sources": [_brief(s) for s in res["sources"]]} if keep_sources else {})}
            except Exception as exc:                                  # noqa: BLE001
                pred, rec[mode] = "", {"answer": "", "graded_on": "",
                                       "error": f"{type(exc).__name__}: {exc}"}
            with timing.stage("eval.grade"):
                rec[mode]["label"] = grade(chat, q["question"], q["answer"], pred)
            rec[mode]["timing"] = timing.take()
        rows.append(rec)
        if i % 10 == 0 or i == len(questions):
            print(f"  {i}/{len(questions)}  {(time.time() - t0) / 60:.1f} min", flush=True)
            save()
    save()
    summ = summarize(rows, modes)
    for m, s in summ.items():
        if s["branch_failed"]:
            print(f"  WARNING {m}: a branch failed on {s['branch_failed']}/{s['n']} questions (see 'branch_failed')",
                  flush=True)
    return summ
