"""P0（TaskLedger / 验证门 / ask / 双档）与 P1（Private 白名单 / AppNotes / MCP 确认 / 脱敏 / 评测集）测试。"""
from __future__ import annotations

from freefall_win.desktop.capture import Frame
from freefall_win.agent.commands import parse
from freefall_win.core.config import Settings, redact_secrets
from freefall_win.core.ledger import TaskLedger, is_long_task
from freefall_win.providers.llm import Msg


def _fake_ob(app="notepad.exe", title="无标题 - 记事本"):
    from PIL import Image
    from freefall_win.agent.loop import Observation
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
    sc = lg.checkpoint_score()
    assert sc["passed"] == 1 and sc["total"] == 2 and sc["score"] == 0.5
    txt = lg.compact()
    assert "报销填表" in txt and "128.00 (报销单)" in txt and f"{id2}. 填餐饮费" in txt


def test_parse_todo_check_ask():
    c1 = parse('todo "核对总金额"')
    assert c1.verb == "todo" and c1.args["text"] == "核对总金额"
    c2 = parse('check "#1"')
    assert c2.verb == "check" and c2.args["text"] == "#1"
    c3 = parse('ask "选择导出格式|CSV|Excel"')
    assert c3.verb == "ask" and c3.args["question"] == "选择导出格式"
    assert c3.args["options"] == ["CSV", "Excel"]


def test_long_task_verification_gate_and_ask(monkeypatch, tmp_path):
    from freefall_win.core import ledger as _lg
    from freefall_win.agent.loop import Agent

    monkeypatch.setattr(_lg, "tasks_dir", lambda: tmp_path)

    turns = [
        'goal "导出月度报表"\nitem add "确认格式"\nask "用哪种格式导出|CSV|Excel"',
        'item done 1 "已按用户选择导出 CSV"\ndone "已导出"',
        'verdict 1 fail "页面尚未出现导出成功提示"',
        'item done 1 "已确认导出成功提示"\ndone "已复核并确认导出成功"',
        'verdict 1 pass "页面显示导出成功"',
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
    assert any(k == "step" and "验证门发现差异" in d.get("desc", "") for k, d in events)
    assert rec["checkpoints"]["score"] == 1.0
    assert rec["checkpoints"]["verified"] is True


def test_app_notes_and_secret_redaction(tmp_path, monkeypatch):
    from freefall_win.core import app_notes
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
    from freefall_win.desktop import win32
    from freefall_win.agent.mcp_server import MCPServer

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


def test_ledger_full_protocol_persistence_and_deterministic_checks(tmp_path, monkeypatch):
    from freefall_win.core import ledger as _lg

    monkeypatch.setattr(_lg, "tasks_dir", lambda: tmp_path)

    c_goal = parse('goal "核对采购单"')
    c_con = parse('constraint "提交前必须确认"')
    c_add = parse(f'item add "生成报表" expect "file:{tmp_path.as_posix()}/out.txt contains \'OK\'"')
    c_done = parse('item done 1 "已生成"')
    c_fact1 = parse('fact "总额" "¥1240" "报价单"')
    c_fact2 = parse('fact "总额" "¥1284.5" "发票" auth')
    c_ver = parse('verdict 1 pass "已核对"')
    assert c_goal.verb == "goal" and c_con.verb == "constraint"
    assert c_add.verb == "item_add" and "out.txt" in c_add.args["expect"]
    assert c_done.verb == "item_done" and c_fact2.args["auth"] is True and c_ver.args["passed"] is True

    lg = TaskLedger(goal=c_goal.args["text"])
    lg.add_constraint(c_con.args["text"])
    lg.add_item(c_add.args["text"], c_add.args["expect"])
    lg.add_fact(c_fact1.args["key"], c_fact1.args["value"], c_fact1.args["source"])
    lg.add_fact(c_fact2.args["key"], c_fact2.args["value"], c_fact2.args["source"], c_fact2.args["auth"])
    # 敏感词过滤
    ok_sens, _ = lg.add_fact("bank", "6222021234567890123", "chat")
    assert ok_sens is False
    # 冲突事实并列展示
    rendered = lg.compact()
    assert "[authoritative]" in rendered and "← 与权威来源冲突" in rendered

    # 原子落盘与恢复
    p = lg.save()
    assert p.exists()
    resumed = _lg.latest_resumable()
    assert resumed is not None and resumed.task_id == lg.task_id

    # 确定性检查：文件不存在时 fail
    res1 = _lg.run_deterministic_checks(lg)
    assert res1[0][1] is False
    (tmp_path / "out.txt").write_text("status: OK", encoding="utf-8")
    res2 = _lg.run_deterministic_checks(lg)
    assert res2[0][1] is True


def test_dry_run_ask_non_blocking_and_auto_upgrade_at_turn_12(monkeypatch, tmp_path):
    from freefall_win.core import ledger as _lg
    from freefall_win.agent.loop import Agent

    monkeypatch.setattr(_lg, "tasks_dir", lambda: tmp_path)

    # 1. dry-run 下 ask 不阻塞
    turns_dry = ['ask "选哪个？|A|B"', 'done "演练完成"']
    class P1:
        name = "p1"
        def stream(self, sysp, msgs, stop):
            yield turns_dry.pop(0)

    s = Settings(provider="demo", mode="dry-run", workflow_memory=False)
    ag = Agent(s, lambda k, d: None, ask_fn=lambda q, o: (_ for _ in ()).throw(RuntimeError("should not block")))
    monkeypatch.setattr(ag, "_provider", lambda: P1())
    monkeypatch.setattr(ag, "observe", lambda: _fake_ob())
    assert ag._plan_loop("打开某文件", "dry-run", {"steps": []}) == "演练完成"

    # 2. 短任务跑到第 12 轮自动升级为长任务模式（不被 max_turns=15 卡死，能继续到 14 轮完成）
    turn_idx = [0]
    class P2:
        name = "p2"
        def stream(self, sysp, msgs, stop):
            turn_idx[0] += 1
            if turn_idx[0] < 13:
                yield "wait 10"
            elif turn_idx[0] == 13:
                yield 'done "完成"'
            else:
                yield 'verdict 1 pass "ok"'

    s2 = Settings(provider="demo", mode="background", max_turns=15, max_turns_long=30, confirmations=False, workflow_memory=False)
    ag2 = Agent(s2, lambda k, d: None)
    monkeypatch.setattr(ag2, "_provider", lambda: P2())
    monkeypatch.setattr(ag2, "observe", lambda: _fake_ob())
    assert ag2._plan_loop("打开某文件", "background", {"steps": []}) == "完成"
    assert ag2._ledger is not None and turn_idx[0] >= 13


def test_static_prompt_cache_and_streaming_first_token():
    from freefall_win.agent.prompt import system_prompt
    from freefall_win.providers.llm import lines_from

    p1 = system_prompt("pixels", elements=True, running_apps="a", installed_apps="b")
    p2 = system_prompt("pixels", elements=True, running_apps="c", installed_apps="d")
    assert p1 == p2  # 静态 system_prompt 保护服务端 Prefix Cache

    hits = []
    out = list(lines_from(iter(["say ", '"hi"', "\n", 'done "ok"']), on_first_token=lambda: hits.append(1)))
    assert hits == [1] and out == ['say "hi"', 'done "ok"']


def test_live_address_bar_fallback_and_abort_on_missing():
    from freefall_win.voice.live import resolve_live_lines
    from freefall_win.desktop.uia import Element

    # 1. Chrome 英文地址栏通过同义词命中
    els = [Element(id=3, role="edit", name="Address and search bar", rect=(100, 50, 400, 30))]
    res1 = resolve_live_lines(['click @"地址栏"', 'type "chatgpt.com"'], els, None)
    assert res1 == ["press #3", 'type "chatgpt.com"']

    # 2. 找不到地址栏时自动降级 Ctrl+L
    res2 = resolve_live_lines(['click @"地址栏"', 'type "chatgpt.com"'], [], None)
    assert res2 == ["press ctrl+l", 'type "chatgpt.com"']

    # 3. 找不到普通按钮时阻断后续输入，不在桌面乱打字
    res3 = resolve_live_lines(['click @"不存在按钮"', 'type "危险"'], [], None)
    assert res3 == ['say "未找到控件：不存在按钮"']


def test_short_task_login_ask_and_resume(monkeypatch):
    from freefall_win.agent.loop import Agent

    turns = [
        'ask "请先完成登录，完成后点继续|我已登录，继续"',
        'done "已输入生成一只猫并提交"',
    ]

    class FakeP:
        name = "fake"
        def stream(self, sysp, msgs, stop):
            assert "Login handling:" in sysp
            yield turns.pop(0)

    asked = []
    s = Settings(provider="demo", mode="background", confirmations=False, workflow_memory=False)
    ag = Agent(s, lambda k, d: None, ask_fn=lambda q, o: (asked.append(q), "我已登录，继续")[1])
    monkeypatch.setattr(ag, "_provider", lambda: FakeP())
    monkeypatch.setattr(ag, "observe", lambda: _fake_ob())
    out = ag._plan_loop("打开chatgpt.com输入生成一只猫", "background", {"steps": []})
    assert out == "已输入生成一只猫并提交"
    assert len(asked) == 1


def test_think_command_and_high_detail_vision(monkeypatch):
    from freefall_win.agent.loop import Agent

    c = parse('think "遇到登录弹窗，先点击 Log in"')
    assert c.verb == "think" and "登录弹窗" in c.args["text"]

    events = []
    seen_details = []

    class FakeP:
        name = "fake"
        def stream(self, sysp, msgs, stop):
            seen_details.append(msgs[-1].image_detail)
            yield 'think "当前界面清晰，直接完成"\ndone "ok"'

    s = Settings(provider="demo", mode="background", confirmations=False, workflow_memory=False)
    ag = Agent(s, lambda k, d: events.append((k, d)))
    monkeypatch.setattr(ag, "_provider", lambda: FakeP())
    monkeypatch.setattr(ag, "observe", lambda: _fake_ob())
    assert ag._plan_loop("打开记事本", "background", {"steps": []}) == "ok"
    assert seen_details == ["high"]
    assert any(k == "step" and "💭 当前界面清晰" in d.get("desc", "") for k, d in events)


def test_uia_prioritize_preserves_bottom_input_and_focused():
    from freefall_win.desktop.uia import Element, prioritize_elements

    els = [Element(0, "menuitem", f"Menu{i}", (10 + (i % 10) * 80, 30 + (i // 10) * 24, 60, 20)) for i in range(120)]
    bottom_edit = Element(0, "edit", "输入框", (100, 900, 600, 40), focused=True)
    bottom_send = Element(0, "button", "发送", (720, 900, 80, 40))
    els.extend([bottom_edit, bottom_send])

    res = prioritize_elements(els, limit=80)
    assert len(res) == 80
    names = [e.name for e in res]
    assert "输入框" in names
    assert "发送" in names
    focused_els = [e for e in res if e.focused]
    assert len(focused_els) == 1 and focused_els[0].name == "输入框"


def test_prompt_context_sparse_elements_hints_locate():
    from freefall_win.agent.prompt import build_context

    ctx = build_context(
        task="点击微信发送按钮", width=1280, height=720, turn=1, max_turns=10,
        app="WeChat.exe", title="微信", cursor=None, elements=[], held=[],
        confirmed=[], feedback=[], notes=[], space="norm1000", mode="background", history=[],
    )
    assert "locate" in ctx
    assert "custom-drawn" in ctx


def test_fmt_el_marks_focused():
    from freefall_win.agent.loop import Agent
    from freefall_win.desktop.uia import Element

    s = Settings(provider="demo", mode="background", confirmations=False, workflow_memory=False)
    ag = Agent(s, lambda k, d: None)
    ob = _fake_ob()
    el = Element(3, "edit", "搜索", (100, 100, 200, 40), focused=True)
    line = ag._fmt_el(el, ob.frame, "norm1000")
    assert "[FOCUSED]" in line
    assert '#3 edit "搜索"' in line


def test_win32_focus_window_alias(monkeypatch):
    from freefall_win.desktop import win32

    brought = []
    monkeypatch.setattr(win32, "list_windows", lambda limit=40: [(101, "WeChat.exe", "微信"), (102, "notepad.exe", "无标题 - 记事本")])
    monkeypatch.setattr(win32, "bring_to_front", lambda hwnd: brought.append(hwnd) or True)

    assert win32.focus_window_by_name("微信") == "微信"
    assert brought == [101]
    assert win32.focus_window_by_name("记事本") == "无标题 - 记事本"
    assert brought == [101, 102]


def test_browser_tabs_cache_and_fast_select():
    from freefall_win.browser.cdp import BrowserCDP, BrowserController

    class FakeExt:
        def __init__(self):
            self.calls = 0
        def is_connected(self):
            return True
        def tabs(self):
            self.calls += 1
            return [{"id": "1", "index": 1, "title": "Tab A", "url": "https://a.com", "active": True, "source": "ext"}]

    cdp = BrowserCDP(port=19999)
    cdp._targets = lambda: []
    ext = FakeExt()
    ctrl = BrowserController(cdp=cdp, ext=ext)

    t1 = ctrl.tabs(use_cache=True)
    t2 = ctrl.tabs(use_cache=True)
    assert len(t1) == 1 and t2 == t1
    assert ext.calls == 1  # 第二次命中缓存，零 RPC 阻塞
    assert ctrl.cached_tabs()[0]["title"] == "Tab A"


def test_agent_locked_desktop_app_context():
    from freefall_win.agent.loop import Agent
    from freefall_win.agent.prompt import build_context

    s = Settings(provider="demo", mode="background", confirmations=False, workflow_memory=False)
    ag = Agent(s, lambda k, d: None)
    ag.set_locked_app(12345, "WeChat.exe", "微信")
    assert ag._locked_target == (12345, "WeChat.exe", "微信")

    ctx = build_context(
        task="读取最新消息并回复收到", width=1280, height=720, turn=1, max_turns=10,
        app="WeChat.exe", title="微信", cursor=None, elements=[], held=[],
        confirmed=[], feedback=[], notes=[], space="norm1000", mode="background", history=[],
        locked_app='WeChat.exe — "微信"',
    )
    assert "Locked target PC app (UIA prioritized): WeChat.exe" in ctx

    ag.set_locked_app(0)
    assert ag._locked_target is None


def test_cv_diff_detects_remote_tile_change():
    import numpy as np
    from freefall_win.desktop.capture import compute_cv_arrays, cv_diff

    base = np.full((54, 96), 40, dtype=np.uint8)
    f1 = compute_cv_arrays(base)
    assert cv_diff(f1, compute_cv_arrays(base.copy()))["changed"] is False

    # 模拟屏幕右下角 2 个以上 tile 出现弹窗变化
    changed_img = base.copy()
    changed_img[36:54, 72:96] = 220
    res = cv_diff(f1, compute_cv_arrays(changed_img))
    assert res["changed"] is True
    assert res["changed_tiles"] >= 2


def test_semantic_wait_for_and_gone_commands():
    from freefall_win.agent.commands import describe

    c1 = parse('wait for "发送|完成"')
    assert c1.verb == "wait" and c1.args["cond"] == "for" and c1.args["target"] == "发送|完成"
    assert "等待出现" in describe(c1)

    c2 = parse('wait gone "加载中" 3000')
    assert c2.verb == "wait" and c2.args["cond"] == "gone" and c2.args["ms"] == 3000
    assert "等待消失" in describe(c2)


def test_cli_provider_routing_and_stream(monkeypatch, tmp_path):
    import io, threading
    from freefall_win.providers import cli_runner
    from freefall_win.providers.llm import make_provider

    s = Settings(provider="codex-cli")
    p = make_provider(s)
    assert isinstance(p, cli_runner.CLIProvider)
    assert p.fmt == "cli-codex"

    img_p = tmp_path / "shot.jpg"
    img_p.write_bytes(b"fakejpg")
    cmd, stdin_txt = p._build_command(["codex.cmd"], "hello task", [img_p])
    assert "exec" in cmd and "--skip-git-repo-check" in cmd and "-i" in cmd and cmd[-1] == "-"
    assert stdin_txt == "hello task"

    # 验证 Claude stream-json 解析与 markdown 围栏过滤
    cp = make_provider(Settings(provider="claude-cli"))
    assert cp._parse_stream_line('{"type":"stream_event","event":{"delta":{"type":"text_delta","text":"done \\"ok\\""}}}') == 'done "ok"'
    assert cp._parse_stream_line("```") == ""

    # 验证流式执行与临时截图清理
    class FakeProc:
        def __init__(self, *a, **kw):
            self.stdin = io.StringIO()
            self.stdout = io.StringIO('say "ok"\ndone "cli ok"\n')
            self.stderr = io.StringIO("")
        def wait(self, timeout=None):
            return 0
        def poll(self):
            return 0

    monkeypatch.setattr(cli_runner, "find_cli_executable", lambda _name: ["codex.cmd"])
    monkeypatch.setattr(cli_runner.subprocess, "Popen", FakeProc)
    out = list(p.stream("sys", [Msg("user", "task", [b"\xff\xd8\xff"])], threading.Event()))
    assert out == ['say "ok"\n', 'done "cli ok"\n']


def test_qwen_norm1000_space_and_ab_loop_detection(monkeypatch):
    from freefall_win.core.config import PRESETS
    from freefall_win.agent.loop import Agent

    assert PRESETS["qwen"].space == "norm1000"

    seen_feedback = []

    class FakeP:
        name = "fake"
        def __init__(self):
            self.n = 0
        def stream(self, sysp, msgs, stop):
            self.n += 1
            if "loop detected" in msgs[-1].text:
                seen_feedback.append(msgs[-1].text)
                yield 'done "recovered"'
                return
            # 模拟 A -> B -> A 交替重复点头像与 locate
            if self.n in (1, 3):
                yield "click 90 196 left"
            else:
                yield "wait 10"

    s = Settings(provider="demo", mode="background", confirmations=False, workflow_memory=False)
    ag = Agent(s, lambda k, d: None)
    monkeypatch.setattr(ag, "_provider", lambda: FakeP())
    monkeypatch.setattr(ag, "observe", lambda: _fake_ob())
    out = ag._plan_loop("打开老婆大人聊天框", "background", {"steps": []})
    assert out == "recovered"
    assert len(seen_feedback) == 1
