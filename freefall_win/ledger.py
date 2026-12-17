"""任务状态台账（Task Ledger）与长/短任务双档路由判定。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_LONG_KW = re.compile(
    r"慢慢做|长任务|依次|逐个|逐篇|逐条|批量|全部|所有|对比|核对|汇总|同步|搬运|整理|填表|报销|采购|交叉|多步|校验|询问|先.*再|然后|前先|后再|并.*保存|决定"
)


def is_long_task(text: str) -> bool:
    """短指令走极速路径；多阶段/跨应用/批处理/明确要求稳妥核对时启用长任务台账与验证门。"""
    t = (text or "").strip()
    if not t:
        return False
    if _LONG_KW.search(t):
        return True
    # 超过 2 个分句且字数较长视为复合长任务
    clauses = [c for c in re.split(r"[，,；;。！？\n]+", t) if c.strip()]
    return len(clauses) >= 2 and len(t) >= 22


@dataclass
class TaskLedger:
    goal: str
    constraints: list[str] = field(default_factory=list)
    todos: list[dict] = field(default_factory=list)
    facts: dict[str, tuple[str, str]] = field(default_factory=dict)
    answers: list[tuple[str, str]] = field(default_factory=list)
    verified_done: bool = False

    def add_todo(self, text: str) -> int:
        t = (text or "").strip()
        if not t:
            return 0
        for item in self.todos:
            if item["text"] == t:
                return item["id"]
        nid = len(self.todos) + 1
        self.todos.append({"id": nid, "text": t, "done": False})
        self.verified_done = False
        return nid

    def check_todo(self, ref: str) -> bool:
        q = (ref or "").strip().lstrip("#")
        if not q:
            return False
        if q.isdigit():
            idx = int(q)
            for item in self.todos:
                if item["id"] == idx:
                    item["done"] = True
                    return True
        ql = q.lower()
        hit = False
        for item in self.todos:
            if ql in item["text"].lower():
                item["done"] = True
                hit = True
        return hit

    def add_note(self, raw: str) -> None:
        s = (raw or "").strip()
        if not s:
            return
        if s.startswith(("约束:", "约束：", "constraint:", "Constraint:")):
            c = s.split(":", 1)[-1].split("：", 1)[-1].strip()
            if c and c not in self.constraints:
                self.constraints.append(c)
            return
        src = "observed"
        if " @" in s:
            s, src = s.rsplit(" @", 1)
            src = src.strip() or "observed"
        if "=" in s:
            k, v = s.split("=", 1)
            k, v = k.strip(), v.strip()
            if k:
                self.facts[k] = (v, src)
                return
        self.facts[f"fact_{len(self.facts) + 1}"] = (s, src)

    def add_answer(self, question: str, answer: str) -> None:
        self.answers.append((question.strip(), answer.strip()))
        self.facts[f"user_choice_{len(self.answers)}"] = (answer.strip(), "user")

    def pending_todos(self) -> list[str]:
        return [f"#{x['id']} {x['text']}" for x in self.todos if not x["done"]]

    def checkpoint_score(self) -> dict:
        total = len(self.todos)
        passed = sum(1 for x in self.todos if x["done"])
        score = round(passed / total, 3) if total else (1.0 if self.verified_done else 0.0)
        return {"passed": passed, "total": total, "score": score}

    def compact(self) -> str:
        lines = [f"Goal: {self.goal[:120]}"]
        if self.constraints:
            lines.append("Constraints: " + "; ".join(self.constraints[-5:]))
        if self.todos:
            items = [f"{'[x]' if t['done'] else '[ ]'} #{t['id']} {t['text'][:50]}" for t in self.todos[-10:]]
            lines.append("Todos: " + " | ".join(items))
        if self.facts:
            f_items = [f"{k}={v} (@{src})" for k, (v, src) in list(self.facts.items())[-8:]]
            lines.append("Facts: " + " | ".join(f_items))
        if self.answers:
            a_items = [f"Q:{q[:25]} -> A:{a[:30]}" for q, a in self.answers[-4:]]
            lines.append("User answers: " + " | ".join(a_items))
        return "\n".join(lines)
