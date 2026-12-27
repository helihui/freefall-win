"""大脑主循环端到端（离线）：假截屏、假 UIA、假模型、记录型执行器。"""
import threading
import time

from PIL import Image

from freefall_win.agent import loop as A
from freefall_win.desktop import capture
from freefall_win.desktop import uia
from freefall_win.desktop import win32
from freefall_win.core.config import Settings


class FakeExec:
    def __init__(self):
        self.calls = []
        self.mode = "drive"
        self.held_keys = []
        self.last_injected = 0.0
        self.dry = False

    def release_everything(self):
        pass

    def __getattr__(self, name):
        def f(*a, **kw):
            self.calls.append((name, *a))
            return "ok"
        return f


class FakeProvider:
    name = "fake"

    def __init__(self, turns):
        self.turns = turns
        self.contexts = []
        self.system_prompts = []

    def warmup(self):
        pass

    def stream(self, system, messages, stop):
        self.system_prompts.append(system)
        self.contexts.append(messages[-1].text)
        t = len(self.contexts) - 1
        for line in self.turns[min(t, len(self.turns) - 1)]:
            yield line + "\n"


def _setup(monkeypatch, settings, turns, confirm=lambda d, r: True):
    mon = win32.Monitor(0, "D1", 100, 0, 2000, 1000, True)
    monkeypatch.setattr(win32, "working_monitor", lambda: mon)
    monkeypatch.setattr(win32, "foreground_window", lambda: 42)
    monkeypatch.setattr(win32, "window_pid", lambda h: 1)
    monkeypatch.setattr(win32, "active_app", lambda: ("notepad.exe", "无标题"))
    monkeypatch.setattr(win32, "running_apps", lambda: [("notepad.exe", "无标题", "C:\\Windows\\notepad.exe")])
    monkeypatch.setattr(A, "installed_apps", lambda: [("记事本", "Microsoft.WindowsNotepad")])
    from freefall_win.desktop import executor as EX
    monkeypatch.setattr(EX, "start_apps", lambda refresh=False: [("记事本", "Microsoft.WindowsNotepad")])
    monkeypatch.setattr(win32, "cursor_pos", lambda: (600, 500))
    monkeypatch.setattr(capture, "capture", lambda m, e=1280: capture.Frame(Image.new("RGB", (1000, 500)), 100, 0, 2000, 1000))
    monkeypatch.setattr(capture, "wait_settled", lambda *a, **k: 0.0)
    els = [uia.Element(1, "button", "发送", (1100, 500, 100, 50)), uia.Element(2, "edit", "搜索框", (300, 100, 400, 40))]
    monkeypatch.setattr(uia, "elements", lambda h, clip=None, timeout=1.5: els)
    monkeypatch.setattr(uia, "element_at", lambda x, y: ("button", "搜索"))
    monkeypatch.setattr(uia, "focused", lambda: ("edit", "", False))
    pressed = []
    monkeypatch.setattr(uia, "press", lambda el: pressed.append(el.id) or "invoke")
    monkeypatch.setattr(uia, "focus", lambda el: None)
    events = []
    ag = A.Agent(settings, lambda k, d: events.append((k, d)), confirm)
    ag.executor = FakeExec()
    ag.provider = FakeProvider(turns)
    ag._log = lambda *a: None
    return ag, events, pressed


def _run(ag, text):
    assert ag.submit(text)
    for _ in range(300):
        if not ag.busy:
            break
        time.sleep(0.01)
    assert not ag.busy


def test_pixel_coords_and_done(monkeypatch):
    s = Settings(provider="openai", coord_space="pixels", mode="drive")
    ag, events, _ = _setup(monkeypatch, s, [["click 500 250", 'type "你好"', "press enter"], ['done "完成了"']])
    _run(ag, "在搜索框输入你好")
    calls = ag.executor.calls
    assert calls[0] == ("click", 1100, 500, "left", 1)  # 截图 (500,250) -> 屏幕 100+1000, 500
    assert calls[1] == ("type_text", "你好")
    assert calls[2] == ("press", ["enter"])
    assert ("done", {"text": "完成了"}) in events
    # 上下文里有元素表与前台应用
    ctx = ag.provider.contexts[0]
    assert '#1 button "发送" @525,262' in ctx and "notepad.exe" in ctx


def test_custom_system_prompt_rules(monkeypatch):
    s = Settings(provider="openai", mode="drive", system_role="Desktop helper",
                 action_rules="Prefer local apps. Click UI before launching commands.")
    ag, _, _ = _setup(monkeypatch, s, [['done "ok"']])
    _run(ag, "完成任务")
    prompt = ag.provider.system_prompts[0]
    assert "You are Freefall" in prompt
    assert "Desktop helper" in prompt
    assert "Prefer local apps." in prompt
    assert "Click UI before launching commands." in prompt
    assert "Use the web only if no suitable local app exists." in prompt
    user_ctx = ag.provider.contexts[0]
    assert "Installed local apps" in user_ctx
    assert "记事本" in user_ctx


def test_norm1000_space(monkeypatch):
    s = Settings(provider="gemini", mode="drive")
    ag, events, _ = _setup(monkeypatch, s, [["click 500 500", 'done "ok"']])
    _run(ag, "点中间")
    assert ag.executor.calls[0][:3] == ("click", 1100, 500)
    assert "@525,525" in ag.provider.contexts[0]  # 元素坐标也换成 0-1000 网格


def test_risky_element_confirm_declined(monkeypatch):
    s = Settings(provider="openai", coord_space="pixels", mode="drive")
    asked = []
    ag, events, pressed = _setup(monkeypatch, s, [["press #1", "click 1 1"], ['done "好"']],
                                 confirm=lambda d, r: asked.append((d, r)) or False)
    _run(ag, "发送消息")
    assert asked and "发送" in asked[0][0]
    assert pressed == []                       # 被拒绝，没按
    assert ag.executor.calls == []             # 本轮剩余命令被丢弃
    assert "declined" in ag.provider.contexts[1]


def test_element_press_and_instant(monkeypatch):
    s = Settings(provider="openai", coord_space="pixels", mode="drive")
    ag, events, pressed = _setup(monkeypatch, s, [["press #2", 'done "ok"']])
    _run(ag, "点搜索框")
    assert pressed == [2]
    ag.provider.contexts.clear()
    _run(ag, "向下滚动")
    assert ag.provider.contexts == []          # 即时命令不调模型
    assert ag.executor.calls[-1][0] == "scroll"


def test_dangerous_text_denied(monkeypatch):
    s = Settings(provider="openai", coord_space="pixels", mode="drive")
    ag, events, _ = _setup(monkeypatch, s, [['type "format c: /q"'], ['done "停"']])
    _run(ag, "清理磁盘")
    assert ag.executor.calls == []
    assert "refused" in ag.provider.contexts[1]


def test_stop(monkeypatch):
    s = Settings(provider="openai", coord_space="pixels", mode="drive")
    ag, events, _ = _setup(monkeypatch, s, [["wait 5000", "click 1 1"]])
    ag.submit("等一下")
    time.sleep(0.2)
    ag.cancel("测试停止")
    for _ in range(200):
        if not ag.busy:
            break
        time.sleep(0.01)
    assert not ag.busy and ag.executor.calls == [("release_everything",)] * len(ag.executor.calls)


def test_interrupt_and_multi_utterance_merge(monkeypatch):
    s = Settings(provider="openai", coord_space="pixels", mode="drive")
    # 1. 有意义可执行指令自动排队顺序快速执行（不打断前一条）
    ag, events, _ = _setup(monkeypatch, s, [["wait 250", 'done "第一条完成"'], ['done "第二条完成"']])
    assert ag.submit("帮我打开记事本准备写东西", interrupt=True)
    for _ in range(100):
        if ag.provider.contexts:
            break
        time.sleep(0.01)
    assert ag.submit("读取当前 AI 回复内容", interrupt=True)
    for _ in range(300):
        if not ag.busy:
            break
        time.sleep(0.01)
    assert not ag.busy
    assert any(k == "queued" and d["text"] == "读取当前 AI 回复内容" for k, d in events)
    done_texts = [d["text"] for k, d in events if k == "done"]
    assert done_texts == ["第一条完成", "第二条完成"]

    # 2. 明确纠偏词（如“先停一下，改成…”）则立刻打断并融合执行
    ag2, events2, _ = _setup(monkeypatch, s, [["wait 5000", "click 1 1"], ['done "已改向执行"']])
    assert ag2.submit("打开计算器算账", interrupt=True)
    for _ in range(100):
        if ag2.provider.contexts:
            break
        time.sleep(0.01)
    assert ag2.submit("先停一下，改成写一首春天的诗", interrupt=True)
    for _ in range(300):
        if not ag2.busy:
            break
        time.sleep(0.01)
    assert not ag2.busy
    assert any(k == "done" and d["text"] == "已改向执行" for k, d in events2)


def test_input_mode_append_vs_replace(monkeypatch):
    # 默认 append：不发 ctrl+a/backspace，而是 ctrl+end 追加输入
    s_app = Settings(provider="openai", coord_space="pixels", mode="drive", input_mode="append")
    ag1, _, _ = _setup(monkeypatch, s_app, [['type #2 "追加"', 'done "ok"']])
    _run(ag1, "输入")
    press_calls1 = [c for c in ag1.executor.calls if c[0] == "press"]
    assert ("press", ["ctrl", "end"]) in press_calls1
    assert ("press", ["ctrl", "a"]) not in press_calls1

    # replace：先 ctrl+a + backspace 清空，再放入新内容
    s_rep = Settings(provider="openai", coord_space="pixels", mode="drive", input_mode="replace")
    ag2, _, _ = _setup(monkeypatch, s_rep, [['type #2 "新内容"', 'done "ok"']])
    _run(ag2, "清空输入")
    press_calls2 = [c for c in ag2.executor.calls if c[0] == "press"]
    assert ("press", ["ctrl", "a"]) in press_calls2 and ("press", ["backspace"]) in press_calls2
