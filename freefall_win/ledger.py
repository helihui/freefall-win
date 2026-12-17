"""任务状态台账（Task Ledger）：持久化状态、冲突消解、敏感过滤、确定性验证与部分分。"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .config import data_dir

_LONG_KW = re.compile(
    r"慢慢做|长任务|仔细核对|依次|逐个|逐篇|逐条|批量|全部|所有|对比|核对|汇总|同步|搬运|整理|填表|报销|采购|交叉|多步|校验|询问|先.*再|然后|前先|后再|并.*保存|决定"
)
_SENSITIVE_RE = re.compile(
    r"(?i)(password|passwd|密码|验证码|pin码|银行卡|cvv|sk-[A-Za-z0-9]{10,}|gho_[A-Za-z0-9]{10,}|AIza[A-Za-z0-9\-_]{10,}|\b\d{16,19}\b)"
)


def is_long_task(text: str, mode: str = "auto") -> bool:
    """长/短任务双档路由判定：auto | always | never。"""
    if mode == "always":
        return True
    if mode == "never":
        return False
    t = (text or "").strip()
    if not t:
        return False
    if _LONG_KW.search(t):
        return True
    clauses = [c for c in re.split(r"[，,；;。！？\n]+", t) if c.strip()]
    return len(clauses) >= 2 and len(t) >= 22


def tasks_dir() -> Path:
    d = data_dir() / "tasks"
    d.mkdir(parents=True, exist_ok=True)
    return d


@dataclass
class LedgerItem:
    id: int
    text: str
    status: str = "pending"   # pending | doing | done | blocked | failed
    evidence: str = ""
    expect: str = ""


@dataclass
class LedgerFact:
    key: str
    value: str
    source: str = "observed"
    authoritative: bool = False


@dataclass
class TaskLedger:
    goal: str
    task: str = ""
    task_id: str = field(default_factory=lambda: f"{int(time.time())}-{uuid.uuid4().hex[:6]}")
    constraints: list[str] = field(default_factory=list)
    items: list[LedgerItem] = field(default_factory=list)
    facts: list[LedgerFact] = field(default_factory=list)
    questions: list[dict] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    turn: int = 0
    max_turns: int = 120
    verified_done: bool = False
    completed: bool = False

    def __post_init__(self):
        if not self.task:
            self.task = self.goal

    def _touch(self):
        self.updated_at = time.time()

    def set_goal(self, goal: str) -> None:
        g = (goal or "").strip()[:200]
        if g:
            self.goal = g
            self._touch()

    def add_constraint(self, text: str) -> None:
        c = (text or "").strip()[:200]
        if c and c not in self.constraints:
            if len(self.constraints) >= 10:
                self.constraints.pop(0)
            self.constraints.append(c)
            self._touch()

    def add_item(self, text: str, expect: str = "") -> int:
        t = (text or "").strip()[:200]
        if not t:
            return 0
        for it in self.items:
            if it.text == t:
                if expect and not it.expect:
                    it.expect = expect.strip()[:200]
                return it.id
        if len(self.items) >= 50:
            return 0
        nid = len(self.items) + 1
        self.items.append(LedgerItem(id=nid, text=t, expect=(expect or "").strip()[:200]))
        self.verified_done = False
        self._touch()
        return nid

    def _find_item(self, ref: str) -> LedgerItem | None:
        q = (ref or "").strip().lstrip("#")
        if not q:
            return None
        if q.isdigit():
            idx = int(q)
            for it in self.items:
                if it.id == idx:
                    return it
            return None
        ql = q.lower()
        for it in self.items:
            if ql in it.text.lower():
                return it
        return None

    def set_item_status(self, ref: str, status: str, detail: str = "") -> bool:
        it = self._find_item(ref)
        if not it:
            return False
        it.status = status
        if detail:
            it.evidence = detail.strip()[:200]
        if status != "done":
            self.verified_done = False
        self._touch()
        return True

    def add_fact(self, key: str, value: str, source: str = "observed", authoritative: bool = False) -> tuple[bool, str]:
        k = (key or "").strip()[:60]
        v = (value or "").strip()[:200]
        src = (source or "observed").strip()[:80]
        if not k or not v:
            return False, "empty fact"
        if _SENSITIVE_RE.search(f"{k} {v}"):
            return False, "拒绝将密码/验证码/银行卡/密钥等敏感信息写入台账 fact"
        # 冲突保留：同 key 不同值并列保留，若新值带 authoritative 则取消旧同 key 的 authoritative
        if authoritative:
            for f in self.facts:
                if f.key == k:
                    f.authoritative = False
        for f in self.facts:
            if f.key == k and f.value == v and f.source == src:
                if authoritative:
                    f.authoritative = True
                self._touch()
                return True, "ok"
        if len(self.facts) >= 30:
            idx = next((i for i, f in enumerate(self.facts) if not f.authoritative), 0)
            self.facts.pop(idx)
        self.facts.append(LedgerFact(key=k, value=v, source=src, authoritative=authoritative))
        self._touch()
        return True, "ok"

    # ---------------- 兼容简化别名 ----------------
    def add_todo(self, text: str, expect: str = "") -> int:
        return self.add_item(text, expect)

    def check_todo(self, ref: str, evidence: str = "") -> bool:
        return self.set_item_status(ref, "done", evidence)

    def add_note(self, raw: str) -> tuple[bool, str]:
        s = (raw or "").strip()
        if not s:
            return False, "empty"
        if s.startswith(("约束:", "约束：", "constraint:", "Constraint:")):
            c = s.split(":", 1)[-1].split("：", 1)[-1].strip()
            self.add_constraint(c)
            return True, "ok"
        src = "observed"
        if " @" in s:
            s, src = s.rsplit(" @", 1)
            src = src.strip() or "observed"
        if "=" in s:
            k, v = s.split("=", 1)
            return self.add_fact(k, v, src)
        return self.add_fact(f"note_{len(self.facts) + 1}", s, src)

    def add_answer(self, question: str, answer: str, options: list[str] | None = None) -> None:
        self.questions.append({
            "q": question.strip()[:200],
            "options": list(options or []),
            "answer": answer.strip()[:200],
            "ts": time.time(),
        })
        self.add_fact(f"user_ans_{len(self.questions)}", answer.strip(), "user", authoritative=True)
        self._touch()

    def answered_before(self, question: str) -> str | None:
        ql = (question or "").strip().lower()
        for q in self.questions:
            if q.get("q", "").lower() == ql and q.get("answer"):
                return q["answer"]
        return None

    def pending_items(self) -> list[LedgerItem]:
        return [it for it in self.items if it.status in ("pending", "doing")]

    def pending_todos(self) -> list[str]:
        return [f"#{it.id} {it.text}" for it in self.pending_items()]

    def checkpoint_score(self) -> dict:
        total = len(self.items)
        done = sum(1 for it in self.items if it.status == "done")
        score = round(done / total, 3) if total else (1.0 if self.verified_done else 0.0)
        return {
            "passed": done,
            "total": total,
            "score": score,
            "verified": self.verified_done,
            "asks": len(self.questions),
        }

    def state_fingerprint(self) -> str:
        return json.dumps({
            "items": [(i.id, i.status) for i in self.items],
            "facts": len(self.facts),
            "q": len(self.questions),
        }, sort_keys=True)

    def compact(self, max_chars: int = 1200) -> str:
        lines = ["Task ledger (system-kept state; trust this over your memory of earlier turns):"]
        lines.append(f"Goal: {self.goal[:120]}")
        if self.constraints:
            lines.append("Constraints: " + " | ".join(self.constraints[-6:]))
        if self.items:
            lines.append("Items:")
            icons = {"done": "[x]", "doing": "[>]", "blocked": "[!]", "failed": "[✗]", "pending": "[ ]"}
            ordered = [i for i in self.items if i.status != "done"] + [i for i in self.items if i.status == "done"][-8:]
            ordered.sort(key=lambda x: x.id)
            for it in ordered[:20]:
                ev = f" — {it.evidence[:45]}" if it.evidence else ""
                lines.append(f"  {icons.get(it.status, '[ ]')} {it.id}. {it.text[:60]}{ev}")
        if self.facts:
            lines.append("Facts:")
            auth_keys = {f.key for f in self.facts if f.authoritative}
            for f in self.facts[-12:]:
                mark = " [authoritative]" if f.authoritative else ("  ← 与权威来源冲突" if f.key in auth_keys else "")
                lines.append(f"  {f.key} = {f.value[:60]} ({f.source[:30]}){mark}")
        if self.questions:
            lines.append("Answered questions:")
            for q in self.questions[-5:]:
                lines.append(f"  Q: {q['q'][:45]} -> A: {q['answer'][:45]}")
        sc = self.checkpoint_score()
        lines.append(f"Progress: {sc['passed']}/{sc['total']} items done, turn {self.turn}/{self.max_turns}")
        out = "\n".join(lines)
        return out[:max_chars]

    # ---------------- 原子持久化与恢复 ----------------
    def save(self) -> Path:
        p = tasks_dir() / f"{self.task_id}.json"
        tmp = p.with_suffix(".json.tmp")
        payload = {
            "task_id": self.task_id,
            "task": self.task,
            "goal": self.goal,
            "constraints": self.constraints,
            "items": [asdict(i) for i in self.items],
            "facts": [asdict(f) for f in self.facts],
            "questions": self.questions,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "turn": self.turn,
            "max_turns": self.max_turns,
            "verified_done": self.verified_done,
            "completed": self.completed,
        }
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)
        return p

    @classmethod
    def from_file(cls, path: Path) -> TaskLedger:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            goal=raw.get("goal", ""),
            task=raw.get("task", ""),
            task_id=raw.get("task_id", path.stem),
            constraints=list(raw.get("constraints") or []),
            items=[LedgerItem(**x) for x in (raw.get("items") or [])],
            facts=[LedgerFact(**x) for x in (raw.get("facts") or [])],
            questions=list(raw.get("questions") or []),
            created_at=float(raw.get("created_at") or time.time()),
            updated_at=float(raw.get("updated_at") or time.time()),
            turn=int(raw.get("turn") or 0),
            max_turns=int(raw.get("max_turns") or 120),
            verified_done=bool(raw.get("verified_done", False)),
            completed=bool(raw.get("completed", False)),
        )


def latest_resumable() -> TaskLedger | None:
    d = tasks_dir()
    files = sorted(d.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for p in files[:5]:
        try:
            lg = TaskLedger.from_file(p)
            if not lg.completed and lg.items:
                return lg
        except Exception:
            continue
    return None


def cleanup_old_tasks(days: int = 7) -> int:
    cutoff = time.time() - days * 86400
    removed = 0
    for p in tasks_dir().glob("*.json"):
        try:
            if p.stat().st_mtime < cutoff:
                p.unlink()
                removed += 1
        except Exception:
            pass
    return removed


# ---------------- 确定性检查（§4.2，不经模型） ----------------
def check_expect_spec(spec: str, *, elements=None, web_text: str = "", started_at: float = 0.0) -> tuple[bool, str]:
    """校验单条 expect 规格，返回 (是否通过, 硬证据说明)。"""
    sp = (spec or "").strip()
    if not sp:
        return True, ""
    if sp.lower().startswith("file:"):
        rest = sp[5:].strip()
        needle = None
        m = re.match(r'^(.+?)\s+contains\s+["“\'](.+?)["”\']$', rest, re.IGNORECASE)
        if m:
            path_str, needle = m.group(1).strip().strip('"'), m.group(2)
        else:
            path_str = rest.strip().strip('"')
        p = Path(os.path.expanduser(path_str))
        if not p.exists():
            return False, f"文件不存在: {p}"
        if p.stat().st_size <= 0:
            return False, f"文件为空(0B): {p}"
        if needle is not None:
            if p.suffix.lower() in (".xlsx", ".docx", ".pdf", ".zip"):
                if started_at and p.stat().st_mtime < started_at - 1:
                    return False, f"二进制文件未在任务期间更新: {p}"
                return True, f"文件已存在且已更新 ({p.stat().st_size}B)"
            try:
                content = p.read_text("utf-8", errors="ignore")
                if needle not in content:
                    return False, f"文件未包含预期文本 {needle!r}"
            except Exception as e:
                return False, f"读取文件失败: {e}"
        return True, f"文件校验通过 ({p.stat().st_size}B)"

    if sp.lower().startswith("ui:"):
        m = re.match(r'^ui:\s*["“](.+?)["”]\s*=\s*["“](.*)["”]$', sp, re.IGNORECASE)
        if not m:
            return False, f"无效 ui 规格: {sp}"
        target, want = m.group(1).lower(), m.group(2)
        for e in (elements or []):
            name = (getattr(e, "name", "") or "").lower()
            val = str(getattr(e, "value", "") or "")
            if target in name:
                if val == want or want in val:
                    return True, f"UIA元素 {m.group(1)!r} 值为 {val!r}"
                return False, f"UIA元素 {m.group(1)!r} 实际值 {val!r} != {want!r}"
        return False, f"当前前台未找到 UIA 元素 {m.group(1)!r}"

    if sp.lower().startswith("web:"):
        want = sp[4:].strip().strip('"“”')
        if want and want in (web_text or ""):
            return True, f"网页包含 {want!r}"
        return False, f"网页未包含 {want!r}"

    return True, ""


def run_deterministic_checks(ledger: TaskLedger, *, elements=None, web_text: str = "") -> list[tuple[int, bool, str]]:
    """对台账中所有带 expect 规格的项执行程序化硬校验。"""
    results = []
    for it in ledger.items:
        if it.expect:
            ok, reason = check_expect_spec(it.expect, elements=elements, web_text=web_text, started_at=ledger.created_at)
            results.append((it.id, ok, reason))
    return results
