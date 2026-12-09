"""Wall-clock time per pipeline stage.

`with stage("A.ppr"):` adds the elapsed seconds to that stage; `llm(usage)` adds the token counts of an LLM
call to the innermost open stage. `take()` returns what was recorded since the last `take()` and resets, so a
caller can attach the timing of one question to its result. Single-threaded use (the query path is sequential).
"""
from __future__ import annotations

import time
from contextlib import contextmanager

_sec: dict[str, float] = {}
_tok: dict[str, dict[str, int]] = {}
_open: list[str] = []


@contextmanager
def stage(name: str):
    t = time.perf_counter()
    _open.append(name)
    try:
        yield
    finally:
        _open.pop()
        _sec[name] = _sec.get(name, 0.0) + time.perf_counter() - t


def add(name: str, sec: float) -> None:
    _sec[name] = _sec.get(name, 0.0) + sec


def llm(usage) -> None:
    """Record an OpenAI-style `usage` object under the innermost open stage."""
    if not _open or usage is None:
        return
    t = _tok.setdefault(_open[-1], {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0})
    t["calls"] += 1
    t["prompt_tokens"] += int(getattr(usage, "prompt_tokens", 0) or 0)
    t["completion_tokens"] += int(getattr(usage, "completion_tokens", 0) or 0)


def take() -> dict:
    global _sec, _tok
    out = {"sec": {k: round(v, 3) for k, v in _sec.items()}, **({"llm": _tok} if _tok else {})}
    _sec, _tok = {}, {}
    return out
