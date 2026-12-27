"""应用操作技能记忆（Workflow Memory）：
- 每次任务成功完成后，自动沉淀“任务 -> 有效步骤序列”到 %APPDATA%/FreefallWin/memory.json；
- 下次收到类似任务时，通过中英文词元 + bigram 相似度在 1ms 内检索最相关的 1-2 条成功经验，
  直接注入规划上下文，让模型跳过摸索、越用越快越准。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from freefall_win.core.config import data_dir

MAX_MEMORIES = 100


def _mem_file() -> Path:
    return data_dir() / "memory.json"


def _tokens(text: str) -> set[str]:
    """同时提取英文单词和中文 2-gram，对中英文口语模糊匹配都极准。"""
    s = re.sub(r"[\s，。！？、,.!?;；:：\"'“”‘’()（）]+", " ", (text or "").lower()).strip()
    out = set(re.findall(r"[a-z0-9_]+", s))
    zh = "".join(re.findall(r"[\u4e00-\u9fff]+", s))
    if len(zh) == 1:
        out.add(zh)
    else:
        for i in range(len(zh) - 1):
            out.add(zh[i:i + 2])
    return out


def _similarity(a: str, b: str) -> float:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    if inter == 0:
        return 0.0
    return inter / min(len(ta), len(tb)) * 0.6 + inter / len(ta | tb) * 0.4


def load_all() -> list[dict]:
    f = _mem_file()
    if not f.exists():
        return []
    try:
        data = json.loads(f.read_text("utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_all(rows: list[dict]) -> None:
    try:
        _mem_file().write_text(json.dumps(rows[-MAX_MEMORIES:], ensure_ascii=False, indent=2), "utf-8")
    except Exception:
        pass


def record_success(task: str, app: str, steps: list[str], summary: str = "") -> None:
    """记录一次成功的操作经验（忽略空步骤、过长摸索路径或包含敏感输入的步骤）。"""
    clean_steps = [s for s in steps if s and not s.startswith(("wait ", "say ", "note "))]
    if not task.strip() or not (1 <= len(clean_steps) <= 10):
        return
    if any(w in task.lower() for w in ("密码", "password", "验证码", "银行卡", "支付")):
        return
    rows = load_all()
    # 合并高度相似的旧记录
    rows = [r for r in rows if _similarity(r.get("task", ""), task) < 0.85]
    rows.append({
        "t": round(time.time(), 1),
        "task": task.strip()[:120],
        "app": app or "",
        "steps": clean_steps[:10],
        "summary": (summary or "")[:100],
    })
    save_all(rows)


def record_long_template(task: str, app: str, items: list[str], summary: str = "") -> None:
    """长任务（>10 步）仅沉淀 item 结构骨架作为流程模板，不记具体易变值。"""
    clean_items = [f'item add "{x[:60]}"' for x in items if x][:12]
    if not task.strip() or not clean_items:
        return
    rows = load_all()
    rows = [r for r in rows if _similarity(r.get("task", ""), task) < 0.85]
    rows.append({
        "t": round(time.time(), 1),
        "task": task.strip()[:120],
        "app": app or "",
        "steps": clean_items,
        "summary": (summary or "")[:100],
        "template": True,
    })
    save_all(rows)


def recall(task: str, limit: int = 2, min_score: float = 0.35) -> list[str]:
    """检索与当前任务最相似的历史成功操作路径，返回可直接注入 prompt 的文本行。"""
    rows = load_all()
    if not rows or not task.strip():
        return []
    scored = []
    for r in rows:
        sc = _similarity(task, r.get("task", ""))
        if sc >= min_score:
            scored.append((sc, r.get("t", 0), r))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    out = []
    for _sc, _t, r in scored[:limit]:
        app = f" [{r['app']}]" if r.get("app") else ""
        seq = " ; ".join(r.get("steps") or [])
        out.append(f"- Similar task \"{r['task']}\"{app}: {seq}")
    return out


def clear() -> int:
    rows = load_all()
    n = len(rows)
    save_all([])
    return n


_DETERMINISTIC_VERBS = ("open ", "focus_window ", "press ", "type ", "wait ", "web open ")


def fast_replay(task: str, current_app: str = "") -> list[str] | None:
    """对于与历史成功经验极高度匹配（>=0.90）且完全由确定性命令（不依赖易变像素或 #N 编号）构成的流程，
    直接秒级直通复用，省去一次完整大模型调用（<10ms 完成）。"""
    rows = load_all()
    if not rows or not task.strip():
        return None
    best = None
    best_sc = 0.0
    for r in rows:
        sc = _similarity(task, r.get("task", ""))
        if sc >= 0.90 and sc > best_sc:
            steps = r.get("steps") or []
            if steps and all(s.startswith(_DETERMINISTIC_VERBS) for s in steps):
                if not r.get("app") or not current_app or r.get("app").lower() == current_app.lower() or steps[0].startswith(("open ", "focus_window ", "web open ")):
                    best = steps
                    best_sc = sc
    return list(best) if best else None
