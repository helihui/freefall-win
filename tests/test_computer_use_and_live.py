"""原生 Computer Use（Gemini / OpenAI / Anthropic）、SoM 叠图、Live 元素解析、MCP 服务器测试。"""
import json
import threading

import httpx
from PIL import Image

from freefall_win.desktop import capture
from freefall_win.providers import computer_use as CU
from freefall_win.voice import live
from freefall_win.agent import mcp_server
from freefall_win.providers import llm as providers
from freefall_win.desktop import uia
from freefall_win.agent.commands import parse
from freefall_win.core.config import Settings
from freefall_win.providers.llm import Msg, lines_from, make_provider


def _install(base: str, handler):
    key = "/".join(base.split("/", 3)[:3])
    providers._clients[key] = httpx.Client(transport=httpx.MockTransport(handler))


def _sse(events: list) -> bytes:
    return "".join(f"data: {json.dumps(e)}\n\n" for e in events).encode() + b"data: [DONE]\n\n"


def test_gemini_computer_use_actions_and_stream(monkeypatch):
    assert CU.gemini_action_to_lines("click_at", {"x": 500, "y": 500}, 1000, 800) == ["click 500 400"]
    assert CU.gemini_action_to_lines("type_text_at", {"x": 100, "y": 200, "text": "hello", "clear_before_typing": True, "press_enter": True}, 1000, 1000) == [
        "click 100 200", "press ctrl+a", "press delete", 'type "hello"', "press enter"
    ]
    assert CU.gemini_action_to_lines("key_combination", {"keys": "Control_L+Shift_L+T"}, 1000, 1000) == ["press ctrl+shift+t"]
    assert CU.gemini_action_to_lines("navigate", {"url": "https://example.com"}, 1000, 1000) == ['open "https://example.com"']

    monkeypatch.setattr(providers, "get_key", lambda p: "gkey")

    def handler(req):
        body = json.loads(req.content)
        assert body["tools"] == [{"computerUse": {"environment": "ENVIRONMENT_DESKTOP"}}]
        evs = [{"candidates": [{"content": {"parts": [
            {"functionCall": {"name": "click_at", "args": {"x": 500, "y": 250}}},
            {"functionCall": {"name": "press_key", "args": {"key": "Return"}}},
        ]}}]}]
        return httpx.Response(200, content=_sse(evs))

    s = Settings(provider="gemini-cu")
    _install(s.effective_base_url(), handler)
    p = make_provider(s)
    out = list(lines_from(p.stream("sys", [Msg("user", "Screenshot: 1200x800 px", [b"jpg"])], threading.Event())))
    assert out == ["click 600 200", "press enter"]


def test_openai_computer_use_stream(monkeypatch):
    monkeypatch.setattr(providers, "get_key", lambda p: "okey")

    def handler(req):
        assert str(req.url).endswith("/responses")
        body = json.loads(req.content)
        assert body["tools"][0]["type"] == "computer_use_preview"
        assert body["tools"][0]["display_width"] == 1280
        evs = [
            {"type": "response.output_item.done", "item": {"type": "computer_call", "action": {"type": "click", "x": 320, "y": 180, "button": "left"}}},
            {"type": "response.output_item.done", "item": {"type": "computer_call", "action": {"type": "type", "text": "你好"}}},
            {"type": "response.output_item.done", "item": {"type": "computer_call", "action": {"type": "keypress", "keys": ["Return"]}}},
        ]
        return httpx.Response(200, content=_sse(evs))

    s = Settings(provider="openai-cu")
    _install(s.effective_base_url(), handler)
    out = list(lines_from(make_provider(s).stream("sys", [Msg("user", "Screenshot: 1280x720 px", [b"jpg"])], threading.Event())))
    assert out == ["click 320 180 left", 'type "你好"', "press enter"]


def test_anthropic_computer_use_stream(monkeypatch):
    monkeypatch.setattr(providers, "get_key", lambda p: "akey")

    def handler(req):
        assert req.headers["anthropic-beta"] == "computer-use-2025-01-25"
        body = json.loads(req.content)
        assert body["tools"][0]["type"] == "computer_20250124"
        evs = [
            {"type": "content_block_start", "content_block": {"type": "tool_use", "name": "computer"}},
            {"type": "content_block_delta", "delta": {"type": "input_json_delta", "partial_json": '{"action":"double_click","coordinate":[400,300]}'}},
            {"type": "content_block_stop"},
        ]
        return httpx.Response(200, content=_sse(evs))

    s = Settings(provider="anthropic-cu")
    _install(s.effective_base_url(), handler)
    out = list(lines_from(make_provider(s).stream("sys", [Msg("user", "Screenshot: 1000x600 px", [b"jpg"])], threading.Event())))
    assert out == ["double 400 300"]


def test_som_overlay_draws_jpeg():
    f = capture.Frame(Image.new("RGB", (640, 360), (20, 20, 20)), 0, 0, 1280, 720)
    els = [uia.Element(1, "button", "发送", (100, 100, 120, 40)), uia.Element(2, "edit", "输入框", (300, 200, 400, 50))]
    raw = f.jpeg()
    som = capture.annotate_som(f, els)
    assert som[:2] == b"\xff\xd8" and som != raw


def test_live_element_resolution_and_commands():
    els = [uia.Element(1, "button", "发送消息", (100, 100, 80, 30)), uia.Element(2, "edit", "Search Google", (200, 200, 300, 40))]
    f = capture.Frame(Image.new("RGB", (1000, 500)), 0, 0, 1000, 500)
    assert live.find_element("发送", els).id == 1
    assert live.find_element("search", els).id == 2
    assert live.resolve_live_lines(['click @"发送"', 'double @"Search Google"'], els, f) == ["press #1", "double 350 220"]
    assert parse('focus_window "Chrome"').verb == "focus_window"
    assert parse('clipboard "abc"').args["text"] == "abc"
    assert parse("clipboard").args["text"] is None


def test_mcp_protocol():
    srv = mcp_server.MCPServer(live=False)
    r1 = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert r1["result"]["serverInfo"]["name"] == "Freefall-win"
    r2 = srv.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = {t["name"] for t in r2["result"]["tools"]}
    assert {"freefall_observe", "freefall_act", "freefall_run_task", "freefall_windows", "freefall_web", "freefall_stop"} <= names
    # 未加 --live 时拒绝 drive 模式
    r3 = srv.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "freefall_run_task", "arguments": {"text": "x", "mode": "drive"}}})
    assert r3["result"].get("isError") is True


def test_web_cdp_commands_and_safety():
    from freefall_win.core.safety import SafetyGate
    assert parse('web open "https://example.com"').verb == "web_open"
    assert parse('web click w3').args == {"target": "w3"}
    c = parse('web type w2 "hello world" submit')
    assert c.verb == "web_type" and c.args == {"target": "w2", "text": "hello world", "submit": True}
    assert parse("web read").verb == "web_read"
    assert parse("web back").verb == "web_back"
    g = SafetyGate("drive", True, "提交订单")
    assert g.check(parse('web click "提交"')).action == "confirm"
    assert g.check(parse('web click "搜索"')).action == "allow"
    assert g.check(parse('web type w2 "abc" submit')).action == "confirm"


def test_voice_near_field_and_denoise():
    import numpy as np
    from freefall_win.voice import audio as voice
    t = np.arange(800) / 16000
    hum = (0.25 * np.sin(2 * np.pi * 60 * t) * 32767).astype(np.int16).tobytes()
    v = (0.25 * np.sin(2 * np.pi * 1000 * t) * 32767).astype(np.int16).tobytes()
    h_rms, h_ratio, _ = voice.analyze_voice_frame(hum)
    v_rms, v_ratio, _ = voice.analyze_voice_frame(v)
    assert h_ratio < 0.05 and h_rms < 0.01
    assert v_ratio > 0.90 and v_rms > voice.MIC_THRESHOLDS["near"]
    clean = voice.denoise_pcm(v * 20)
    assert len(clean) == len(v) * 20
    # AGC 应显著放大带停顿的轻声人声
    silence = np.zeros(4000, dtype=np.int16).tobytes()
    soft = silence + (0.02 * np.sin(2 * np.pi * 1000 * t) * 32767).astype(np.int16).tobytes() * 15 + silence
    boosted = voice.denoise_pcm(soft)
    assert np.abs(np.frombuffer(boosted, np.int16)).mean() > np.abs(np.frombuffer(soft, np.int16)).mean() * 3.0
    # 停止词识别
    assert live.is_stop_command("停") and live.is_stop_command("别动！") and live.is_stop_command("stop")
    assert not live.is_stop_command("打开记事本")
    # 语气词过滤：不打断、不当作指令
    for w in ("嗯", "啊", "哦哦", "呃...", "嗯哼", "哎呀！", "哈哈", "—", "--", "um", "hmm", "okay"):
        assert live.is_filler_speech(w), w
    for w in ("停", "打开记事本", "点左边那个", "发送"):
        assert not live.is_filler_speech(w), w


def test_privacy_mask_and_workflow_memory_and_patch(tmp_path, monkeypatch):
    import numpy as np
    from freefall_win.core import memory
    # 1. 隐私窗口涂黑
    f = capture.Frame(Image.new("RGB", (400, 200), (200, 200, 200)), 0, 0, 800, 400)
    masked = capture.mask_privacy(f, [(200, 100, 200, 100)])
    # 遮罩区域中心 (150, 75) 应被涂黑，非遮罩区域 (10, 10) 仍为亮灰
    assert masked.image.getpixel((150, 75)) == (12, 12, 16)
    assert masked.image.getpixel((10, 10)) == (200, 200, 200)
    # 2. 技能记忆写入与召回（且屏蔽含密码的敏感任务）
    monkeypatch.setattr(memory, "_mem_file", lambda: tmp_path / "memory.json")
    memory.record_success("打开本地 Codex 输入提示词生成猫", "ChatGPT.exe", ['open "Codex"', 'type #6 "生成猫"'], "ok")
    memory.record_success("输入我的银行卡密码", "bank.exe", ['type "123456"'], "ok")
    recalled = memory.recall("打开 Codex 写提示词")
    assert recalled and 'open "Codex"' in recalled[0]
    assert not memory.recall("银行卡密码")
    assert memory.clear() == 1
    # 3. 动作后局部变化比对
    a = np.zeros((32, 32), dtype=np.int16)
    b = a.copy()
    assert not capture.patch_changed(a, b)
    b[10:20, 10:20] = 80
    assert capture.patch_changed(a, b)


def test_grounder_and_adaptive_aec(monkeypatch):
    import numpy as np
    from freefall_win.voice import aec
    from freefall_win.providers import grounder
    # 1. locate / point 语法解析
    assert parse('locate "右上角设置齿轮"').args == {"target": "右上角设置齿轮", "action": "left"}
    assert parse('locate "图标" double').args == {"target": "图标", "action": "double"}
    assert parse('point "Apply button"').verb == "locate"
    # 2. Grounder 坐标解析（JSON + UI-TARS 格式）
    assert grounder.parse_norm_xy('{"x": 500, "y": 250, "found": true}') == (500.0, 250.0)
    assert grounder.parse_norm_xy("<point>320 640</point>") == (320.0, 640.0)
    assert grounder.parse_norm_xy('{"x": 0, "y": 0, "found": false}') is None
    # 3. 两阶段精修定位
    f = capture.Frame(Image.new("RGB", (1000, 500)), 0, 0, 2000, 1000)
    monkeypatch.setattr(capture, "grab_raw", lambda l, t, w, h: Image.new("RGB", (w, h)))
    calls = []

    def fake_call(base, model, key, b64, target, is_gemini=False):
        calls.append(target)
        return '{"x": 500, "y": 500, "found": true}'

    monkeypatch.setattr(grounder, "_call_vision_grounder", fake_call)
    monkeypatch.setattr(grounder, "get_key", lambda p: "k")
    gr = grounder.ground("设置图标", f, Settings(provider="openai", grounder_refine=True))
    assert gr is not None and gr.refined is True and len(calls) == 2
    assert 980 <= gr.screen_x <= 1020 and 480 <= gr.screen_y <= 520
    # 4. 自适应回声消除（AdaptiveAEC）：收敛后显著压制纯回声
    canceler = aec.AdaptiveAEC(rate=16000, use_loopback=False)
    t = np.arange(800) / 16000
    ref = (0.3 * np.sin(2 * np.pi * 600 * t)).astype(np.float32)
    echo_pcm = (ref * 0.6 * 32767).astype(np.int16).tobytes()
    out_pcm = echo_pcm
    for _ in range(10):
        out_pcm = canceler.process_frame(echo_pcm, ref=ref)
    in_rms = float(np.sqrt(np.mean((np.frombuffer(echo_pcm, np.int16).astype(np.float32)) ** 2)))
    out_rms = float(np.sqrt(np.mean((np.frombuffer(out_pcm, np.int16).astype(np.float32)) ** 2)))
    assert out_rms < in_rms * 0.35, f"AEC did not attenuate echo enough: {out_rms} vs {in_rms}"


def test_fast_utterance_merge_and_next_suggestions():
    from freefall_win.agent import intent_fast
    # 1. 本地轻量多段合并（<1ms，无需 LLM）
    assert intent_fast.merge_utterances(["打开记事本。", "然后写一首诗"]) == "打开记事本然后写一首诗"
    assert intent_fast.merge_utterances(["打开本地的 Codex，", "输入提示词生成一只猫"]) == "打开本地的 Codex，输入提示词生成一只猫"
    assert intent_fast.merge_utterances(["hello", "world"]) == "hello world"
    assert intent_fast.merge_utterances(["打开记事", "记事本写字"]) == "打开记事本写字"
    # 2. 语音直选编号
    assert intent_fast.parse_choice_index("选第一个") == 0
    assert intent_fast.parse_choice_index("第二个选项") == 1
    assert intent_fast.parse_choice_index("3") == 2
    assert intent_fast.parse_choice_index("打开记事本") is None
    # 3. `next` 命令与 3 个下一步建议推理
    c = parse('next "立即发送|润色提示词|清空重来"')
    assert c.verb == "next" and c.args["items"] == ["立即发送", "润色提示词", "清空重来"]
    sugs = intent_fast.suggest_next(task="输入提示词", app="ChatGPT.exe", confirmed=['type #6 "生成猫"'])
    assert len(sugs) == 3 and "发送" in sugs[0]


def test_memory_fast_replay_and_new_instant(tmp_path, monkeypatch):
    from freefall_win.agent import instant
    from freefall_win.core import memory
    monkeypatch.setattr(memory, "_mem_file", lambda: tmp_path / "memory.json")
    memory.record_success("打开记事本写早安", "notepad.exe", ['open "notepad"', 'type "早安"'], "ok")
    assert memory.fast_replay("打开记事本写早安", "notepad.exe") == ['open "notepad"', 'type "早安"']
    # 含易变坐标/控件编号的不走盲目直通
    memory.record_success("点按钮", "app.exe", ["click 100 200"], "ok")
    assert memory.fast_replay("点按钮", "app.exe") is None
    # 新增高频即时命令
    assert instant.match("关闭这个窗口").keys == ("alt", "f4")
    assert instant.match("清空输入框").keys == ("ctrl", "a", "backspace")
    assert instant.match("新建对话").keys == ("ctrl", "shift", "o")


def test_default_stt_is_xiaomi_mimo():
    from freefall_win.core.config import Settings
    s = Settings()
    assert s.stt == "custom"
    assert s.stt_model == "mimo-v2.5-asr"
    assert s.stt_base_url == "https://api.xiaomimimo.com/v1"
    assert s.language == "zh"
    assert s.onboarding_seen is False


def test_onboarding_dialog_steps():
    from PySide6.QtWidgets import QApplication
    from freefall_win.core.config import Settings
    from freefall_win.ui.onboarding_dialog import OnboardingDialog

    app = QApplication.instance() or QApplication([])
    dlg = OnboardingDialog(Settings())
    assert dlg.stack.count() == 4
    assert dlg.stack.currentIndex() == 0
    dlg.go_step(3)
    assert dlg.stack.currentIndex() == 3
    assert dlg.next_btn.text() == "开始使用"
    dlg.close()


def test_browser_tab_selection_and_commands(monkeypatch):
    from freefall_win.browser.cdp import BrowserCDP
    from freefall_win.agent.commands import parse

    c1 = parse('web tab "2"')
    assert c1.verb == "web_tab" and c1.args["query"] == "2"
    c2 = parse("web tabs")
    assert c2.verb == "web_tabs"

    br = BrowserCDP()
    fake_targets = [
        {"id": "t-1", "title": "百度一下", "url": "https://www.baidu.com", "webSocketDebuggerUrl": "ws://1"},
        {"id": "t-2", "title": "ChatGPT", "url": "https://chatgpt.com", "webSocketDebuggerUrl": "ws://2"},
    ]
    activated = []
    monkeypatch.setattr(br, "_targets", lambda: fake_targets)
    monkeypatch.setattr(br._http, "get", lambda u: activated.append(u))
    monkeypatch.setattr(br, "_eval", lambda _expr: {"url": "https://chatgpt.com", "title": "ChatGPT", "elements": [], "text": "hi"})

    snap = br.select_tab("ChatGPT")
    assert snap["title"] == "ChatGPT"
    assert br._selected_id == "t-2"
    assert br._active_ws() == "ws://2"
    assert any(u.endswith("/json/activate/t-2") for u in activated)

    tabs = br.tabs()
    assert len(tabs) == 2 and tabs[1]["active"] is True and tabs[0]["active"] is False

    # 按序号切回第 1 个标签页
    br.select_tab("1")
    assert br._selected_id == "t-1" and br._active_ws() == "ws://1"


def test_extension_bridge_and_dual_channel_controller(monkeypatch):
    import asyncio, json, threading, time
    from freefall_win.browser.cdp import BrowserCDP, BrowserController
    from freefall_win.browser.bridge import ExtensionBridge

    # 启动独立端口上的桥接服务，并用真实 WebSocket 客户端模拟 Chrome 扩展
    bridge = ExtensionBridge(port=19325)
    bridge.ensure_started()

    stop_ev = threading.Event()
    received = []

    def _mock_ext_client():
        async def _run():
            from websockets.asyncio.client import connect
            async with connect("ws://127.0.0.1:19325", proxy=None) as ws:
                while not stop_ev.is_set():
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=0.1)
                    except asyncio.TimeoutError:
                        continue
                    req = json.loads(raw)
                    received.append(req["method"])
                    if req["method"] == "tabs":
                        res = {"tabs": [{"id": "101", "index": 1, "title": "日常 Chrome 页", "url": "https://example.com", "active": True, "source": "ext"}]}
                    elif req["method"] == "select_tab":
                        res = {"url": "https://example.com", "title": "日常 Chrome 页", "elements": ['w1 [btn] "登录"'], "text": "hello"}
                    else:
                        res = "ok"
                    await ws.send(json.dumps({"id": req["id"], "result": res}))
        asyncio.run(_run())

    th = threading.Thread(target=_mock_ext_client, daemon=True)
    th.start()
    for _ in range(30):
        if bridge.is_connected():
            break
        time.sleep(0.05)
    assert bridge.is_connected()

    cdp = BrowserCDP()
    monkeypatch.setattr(cdp, "_targets", lambda: [{"id": "c-1", "title": "CDP 页", "url": "https://cdp.test", "webSocketDebuggerUrl": "ws://c1"}])
    monkeypatch.setattr(cdp, "_eval", lambda _e: {"url": "https://cdp.test", "title": "CDP 页", "elements": [], "text": "cdp"})
    monkeypatch.setattr(cdp._http, "get", lambda _u: None)

    ctrl = BrowserController(cdp=cdp, ext=bridge)
    all_tabs = ctrl.tabs()
    assert len(all_tabs) == 2
    assert all_tabs[0]["source"] == "ext" and all_tabs[1]["source"] == "cdp"

    snap = ctrl.select_tab("ext:101")
    assert snap["title"] == "日常 Chrome 页"
    assert ctrl._channel == "ext"
    assert ctrl.click("w1") == "ok"
    assert "click" in received

    ctrl.select_tab("cdp:c-1")
    assert ctrl._channel == "cdp"

    stop_ev.set()
    th.join(timeout=1.5)


def test_dual_monitor_detection_and_control_indicator(monkeypatch):
    from freefall_win.desktop import win32
    from freefall_win.browser.cdp import _js_control_overlay
    from freefall_win.agent.commands import parse

    mons = [
        win32.Monitor(0, r"\\.\DISPLAY1", 0, 0, 1920, 1080, True),
        win32.Monitor(1, r"\\.\DISPLAY2", 1920, 0, 2560, 1440, False),
    ]
    monkeypatch.setattr(win32, "monitors", lambda: mons)

    assert win32.monitor_label(mons[0], mons) == "主屏"
    assert win32.monitor_label(mons[1], mons) == "扩展屏"
    assert win32.find_monitor("扩展屏").index == 1
    assert win32.find_monitor("主屏").index == 0
    summary = win32.monitor_summary(mons[1])
    assert "[主屏]" in summary and "*[扩展屏]" in summary

    c = parse('screen "扩展屏"')
    assert c.verb == "focus_screen" and c.args["target"] == "扩展屏"

    js_on = _js_control_overlay(True, "freefall-win 正在控制...")
    assert "__ff_control_overlay" in js_on and "freefall-win 正在控制..." in js_on
    js_off = _js_control_overlay(False, "")
    assert "el.remove()" in js_off


def test_fast_web_primitives_and_dirty_batch():
    from freefall_win.agent.commands import parse

    c_scroll = parse("web scroll down")
    assert c_scroll.verb == "web_scroll" and c_scroll.args["direction"] == "down"
    c_wait = parse('web wait "生成完成"')
    assert c_wait.verb == "web_wait" and c_wait.args["target"] == "生成完成"
    c_key = parse('web key "Enter"')
    assert c_key.verb == "web_key" and c_key.args["key"] == "Enter"

    from freefall_win.browser.cdp import _js_control_overlay
    js = _js_control_overlay(True, "freefall-win · 正在点击「发送」")
    assert "__ff_virtual_cursor" in js
    assert "__ffMoveCursorToEl" in js
    assert "正在点击「发送」" in js
