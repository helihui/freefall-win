"""命令行：
    python -m freefall_win                      启动托盘应用
    python -m freefall_win run "打开记事本"      无界面执行（默认演练，加 --live 真执行）
    python -m freefall_win doctor               自检：显示器、无障碍、麦克风、Key、模型连通
    python -m freefall_win elements [秒]        列出前台窗口的无障碍元素（调试）
"""
from __future__ import annotations

import argparse
import sys
import threading
import time


def _cmd_run(a) -> int:
    from freefall_win.desktop import win32
    from freefall_win.agent.loop import Agent
    from freefall_win.core.config import Settings
    win32.enable_dpi_awareness()
    s = Settings.load()
    if a.provider:
        s.provider = a.provider
        s.model = ""
        s.base_url = ""
    if a.model:
        s.model = a.model
    s.mode = a.mode or ("drive" if a.live else "dry-run")
    if s.mode == "drive" and not a.yes:
        ans = input(f"将用真鼠标键盘执行（{s.provider}:{s.effective_model()}），Esc 连按两次可急停。继续？[y/N] ")
        if ans.strip().lower() not in ("y", "yes"):
            return 1
    done = threading.Event()

    def on_event(kind, d):
        if kind == "step" and d.get("status") != "run":
            print(f"  [{d['status']:>6}] {d['text']}  ← {d['raw']}")
        elif kind in ("say", "done", "error", "stopped"):
            print(f"{kind}: {d.get('text') or d.get('reason')}")
        elif kind == "timing":
            print(f"  -- turn {d['turn']}: first line {d['first_line_ms']:.0f}ms, turn {d['turn_ms']:.0f}ms, {d['elements']} elements")
        elif kind == "idle":
            done.set()

    def confirm(desc, reason):
        return input(f"[确认] {desc}（{reason}）执行吗？[y/N] ").strip().lower() in ("y", "yes")

    agent = Agent(s, on_event, confirm)
    hooks = None
    if s.mode == "drive":
        from freefall_win.desktop.hooks import Hooks
        hooks = Hooks(on_kill=lambda: agent.cancel("Esc×2"), on_user_input=agent.user_input)
        hooks.start()
    print(f"任务：{a.text}  [{s.mode} · {s.provider}:{s.effective_model()}]")
    agent.submit(a.text)
    try:
        while not done.wait(0.2):
            pass
    except KeyboardInterrupt:
        agent.cancel("Ctrl+C")
        done.wait(3)
    if hooks:
        hooks.stop()
    return 0


def _cmd_doctor(a) -> int:
    from freefall_win.browser import bridge as browser_bridge
    from freefall_win.desktop import capture
    from freefall_win.desktop import uia
    from freefall_win.core import updater
    from freefall_win.desktop import win32
    from freefall_win.core.config import PRESETS, Settings, get_key
    win32.enable_dpi_awareness()
    s = Settings.load()
    ok = True
    print("显示器：")
    for m in win32.monitors():
        print(f"  {m.name} {m.width}x{m.height} @({m.left},{m.top}){' 主' if m.primary else ''}")
    try:
        f = capture.capture(max_edge=s.image_max)
        print(f"截屏：{f.src_w}x{f.src_h} -> {f.width}x{f.height}，{f.capture_ms:.0f}ms，JPEG {len(f.jpeg()) // 1024}KB")
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"截屏：✕ {e}")
    uia.warmup()
    t0 = time.perf_counter()
    els = uia.elements(win32.foreground_window())
    print(f"无障碍：前台 {win32.active_app()[0] or '?'}，{len(els)} 个元素，{(time.perf_counter() - t0) * 1000:.0f}ms")
    try:
        import sounddevice as sd
        dev = sd.query_devices(kind="input")
        print(f"麦克风：{dev['name']}")
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"麦克风：不可用（{e}）")
    print("API Key（只显示是否存在）：")
    for pid, p in PRESETS.items():
        if p.needs_key:
            print(f"  {p.label:<22} {'✓' if get_key(pid) else '—'}")
    print(f"  {'Groq (语音)':<22} {'✓' if get_key('groq') else '—'}")
    print(f"当前模型：{s.provider}:{s.effective_model()}  坐标系 {s.effective_space()}  模式 {s.mode}")
    print(f"语音识别：{s.stt} ({s.stt_model or '默认'})  Private 白名单：{s.private_app or '关闭'}")
    print(f"浏览器扩展桥接端口：127.0.0.1:{browser_bridge.EXT_PORT}")
    if getattr(a, "ping", False):
        from freefall_win.providers.llm import Msg, make_provider
        try:
            t0 = time.perf_counter()
            out = "".join(make_provider(s).stream('Reply with exactly: done "ok"', [Msg("user", "ping")], threading.Event()))
            print(f"模型连通：✓ {(time.perf_counter() - t0) * 1000:.0f}ms → {out.strip()[:60]}")
        except Exception as e:  # noqa: BLE001
            ok = False
            print(f"模型连通：✕ {e}")
        up = updater.check_for_updates(timeout=2.5)
        if up:
            print(f"发现新版本：{up['latest']}（当前 {up['current']}）→ {up['url']}")
    else:
        print("提示：运行 `freefall doctor --ping` 可实测模型连通与检查更新。")
    return 0 if ok else 1


def _cmd_elements(a) -> int:
    from freefall_win.desktop import uia
    from freefall_win.desktop import win32
    win32.enable_dpi_awareness()
    print(f"{a.delay} 秒后读取前台窗口…")
    time.sleep(a.delay)
    t0 = time.perf_counter()
    els = uia.elements(win32.foreground_window(), timeout=5)
    print(f"{win32.active_app()}  {len(els)} 个元素  {(time.perf_counter() - t0) * 1000:.0f}ms")
    for e in els:
        print(f"#{e.id:<3} {e.role:<10} {e.name!r:<40} {e.rect} {e.value!r}")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        from .ui.app import main as gui
        return gui()
    p = argparse.ArgumentParser(prog="freefall")
    sub = p.add_subparsers(dest="cmd")
    r = sub.add_parser("run", help="无界面执行一个任务")
    r.add_argument("text")
    r.add_argument("--live", action="store_true", help="真执行（默认演练）")
    r.add_argument("--mode", choices=["dry-run", "background", "drive", "guide"])
    r.add_argument("--provider")
    r.add_argument("--model")
    r.add_argument("-y", "--yes", action="store_true")
    d = sub.add_parser("doctor", help="自检")
    d.add_argument("--ping", action="store_true", help="实测模型连通性并检查版本更新")
    e = sub.add_parser("elements", help="列出前台窗口无障碍元素")
    e.add_argument("delay", nargs="?", type=float, default=3.0)
    m = sub.add_parser("mcp", help="启动 MCP 服务器（stdio）")
    m.add_argument("--live", action="store_true", help="允许真实操作桌面（默认仅演练）")
    sub.add_parser("gui", help="启动托盘应用")
    a = p.parse_args(argv)
    if a.cmd == "run":
        return _cmd_run(a)
    if a.cmd == "doctor":
        return _cmd_doctor(a)
    if a.cmd == "elements":
        return _cmd_elements(a)
    if a.cmd == "mcp":
        from freefall_win.agent.mcp_server import serve_stdio
        return serve_stdio(live=a.live)
    from .ui.app import main as gui
    return gui()
