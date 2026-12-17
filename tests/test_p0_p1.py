"""P0（TaskLedger / 验证门 / ask / 双档）与 P1（Private 白名单 / AppNotes / MCP 确认 / 脱敏 / 评测集）测试。"""
from __future__ import annotations

from freefall_win.capture import Frame
from freefall_win.commands import parse
from freefall_win.config import Settings, redact_secrets
from freefall_win.ledger import TaskLedger, is_long_task
from freefall_win.providers import Msg


def _fake_ob(app="notepad.exe", title="无标题 - 记事本"):
    from PIL import Image
    from freefall_win.agent import Observation
    f = Frame(Image.new("RGB", (1280, 720)), 0, 0, 1280, 720, 1.0)
    return Observation(f, [], 123, app, title, [], 1.0)


def test_ledger_and_dual_tier_routing():
    assert is_long_task("打开记事本") is False
    assert is_long_task("刷新网页") is False
    assert is_long_task("打开报销表，依次填入交通费 128 元并核对总计后保存") is True
    assert is_long_task("慢慢做，把三个文件里的金额对比一下") is True

    lg = TaskLedger(goal="报销填表")
    id1 = lg.add_todo("填交通费")
    id2 = lg.add_todo("填餐饮费")
    lg.add_note("约束: 金额保留两位小数")
    lg.add_note("交通费=128.00 @报销单")
    assert lg.check_todo(str(id1)) is True
    assert lg.checkpoint_score() == {"passed": 1, "total": 2, "score": 0.5}
    txt = lg.compact()
    assert "报销填表" in txt and "128.00 (@报销单)" in txt and f"#{id2}" in txt


def test_parse_todo_check_ask():
    c1 = parse('todo "核对总金额"')
    assert c1.verb == "todo" and c1.args["text"] == "核对总金额"
    c2 = parse('check "#1"')
    assert c2.verb == "check" and c2.args["text"] == "#1"
    c3 = parse('ask "选择导出格式|CSV|Excel"')
    assert c3.verb == "ask" and c3.args["question"] == "选择导出格式"
    assert c3.args["options"] == ["CSV", "Excel"]


def test_long_task_verification_gate_and_ask(monkeypatch):
    from freefall_win.agent import Agent

    turns = [
        'todo "确认格式"\nask "用哪种格式导出|CSV|Excel"',
        'check "确认格式"\ndone "已导出"',
        'done "已复核并确认导出成功"',
    ]

    class FakeProvider:
        name = "fake"
        def stream(self, sysp, msgs, stop):
            yield turns.pop(0)

    events = []
    asked = []
    s = Settings(provider="demo", mode="background", confirmations=False, workflow_memory=False)
    ag = Agent(
        s,
        lambda k, d: events.append((k, d)),
        ask_fn=lambda q, opts: (asked.append((q, opts)), "CSV")[1],
    )
    monkeypatch.setattr(ag, "_provider", lambda: FakeProvider())
    monkeypatch.setattr(ag, "observe", lambda: _fake_ob())

    rec = {"steps": []}
    out = ag._plan_loop("依次完成导出并核对结果", "background", rec)
    assert out == "已复核并确认导出成功"
    assert asked == [("用哪种格式导出", ["CSV", "Excel"])]
    assert any(k == "state" and d.get("state") == "paused" for k, d in events)
    assert any(k == "step" and "完成前验证门" in d.get("desc", "") for k, d in events)
    assert rec["checkpoints"]["score"] == 1.0


def test_app_notes_and_secret_redaction(tmp_path, monkeypatch):
    from freefall_win import app_notes
    monkeypatch.setattr(app_notes, "_notes_file", lambda: tmp_path / "app_notes.json")

    for i in range(7):
        app_notes.add_note("EXCEL.EXE", f"笔记{i}")
    got = app_notes.get_notes("excel.exe")
    assert len(got) == 5 and got[0] == "笔记2" and got[-1] == "笔记6"

    raw = "Authorization: Bearer sk-1234567890abcdefg token=gho_abcdef1234567890 api_key=my_secret_key_999"
    clean = redact_secrets(raw)
    assert "1234567890abcdefg" not in clean
    assert "abcdef1234567890" not in clean
    assert "my_secret_key_999" not in clean


def test_mcp_private_mode_and_confirm_gate(monkeypatch):
    from freefall_win import win32
    from freefall_win.mcp_server import MCPServer

    srv = MCPServer(live=True, confirm=lambda desc, reason: False)
    srv.s.private_app = "notepad"
    monkeypatch.setattr(win32, "foreground_window", lambda: 999)
    monkeypatch.setattr(win32, "is_private_allowed", lambda hwnd, pat: False)

    res = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "freefall_act", "arguments": {"lines": ['type "hi"']}}})
    assert res["result"]["isError"] is True
    assert "Private mode active" in res["result"]["content"][0]["text"]


def test_osworld_win_bench_baseline():
    from evals.osworld_win_bench import run_offline_baseline
    rep = run_offline_baseline()
    assert rep["total_cases"] == 25
    assert rep["route_accuracy"] == 1.0
    assert rep["avg_checkpoint_score"] == 1.0
