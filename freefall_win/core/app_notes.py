"""按应用的短笔记（每个应用最多 5 条），仅在任务涉及该应用时注入上下文，减少全局规则串扰。"""
from __future__ import annotations

import json
from pathlib import Path

from freefall_win.core.config import data_dir

MAX_NOTES_PER_APP = 5


def _notes_file() -> Path:
    return data_dir() / "app_notes.json"


def _norm_app(app: str) -> str:
    return (app or "").strip().lower().removesuffix(".exe")


def load_all() -> dict[str, list[str]]:
    f = _notes_file()
    if not f.exists():
        return {}
    try:
        raw = json.loads(f.read_text("utf-8"))
        if isinstance(raw, dict):
            return {str(k): [str(x)[:120] for x in v[:MAX_NOTES_PER_APP]] for k, v in raw.items() if isinstance(v, list)}
    except Exception:
        pass
    return {}


def save_all(data: dict[str, list[str]]) -> None:
    f = _notes_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")


def get_notes(app: str) -> list[str]:
    key = _norm_app(app)
    if not key:
        return []
    return list(load_all().get(key, []))[:MAX_NOTES_PER_APP]


def add_note(app: str, text: str) -> list[str]:
    key = _norm_app(app)
    t = (text or "").strip()[:120]
    if not key or not t:
        return []
    data = load_all()
    cur = [x for x in data.get(key, []) if x != t]
    cur.append(t)
    data[key] = cur[-MAX_NOTES_PER_APP:]
    save_all(data)
    return data[key]


def set_notes(app: str, lines: list[str]) -> list[str]:
    key = _norm_app(app)
    if not key:
        return []
    data = load_all()
    cleaned = [str(x).strip()[:120] for x in lines if str(x).strip()][:MAX_NOTES_PER_APP]
    if cleaned:
        data[key] = cleaned
    else:
        data.pop(key, None)
    save_all(data)
    return cleaned
