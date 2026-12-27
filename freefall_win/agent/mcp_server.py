"""Freefall MCP 服务器（JSON-RPC 2.0 over stdio，零额外依赖）。

运行：`python -m freefall_win mcp`（默认 dry-run；加 `--live` 允许真实操作桌面）。
工具：freefall_observe / freefall_act / freefall_run_task / freefall_windows / freefall_stop。
"""
from __future__ import annotations

import base64
import json
import sys
import threading

from freefall_win.desktop import capture
from freefall_win.desktop import win32
from .. import APP_NAME, __version__
from freefall_win.agent.loop import Agent
from freefall_win.core.config import Settings

TOOLS = [
    {
        "name": "freefall_observe",
        "description": "Capture the current Windows desktop screenshot (optionally with Set-of-Mark #N tags), foreground app, open windows, and UI Automation elements.",
        "inputSchema": {
            "type": "object",
            "properties": {"som": {"type": "boolean", "description": "Draw #N badges on screenshot (default true)"}},
        },
    },
    {
        "name": "freefall_act",
        "description": "Execute Freefall command lines (e.g. 'click 500 300', 'press #5', 'type #2 \"hello\"', 'press ctrl+t', 'open \"notepad\"', 'focus_window \"Chrome\"') through the safety gate.",
        "inputSchema": {
            "type": "object",
            "properties": {"lines": {"type": "array", "items": {"type": "string"}}},
            "required": ["lines"],
        },
    },
    {
        "name": "freefall_run_task",
        "description": "Run a natural-language desktop task autonomously with Freefall's visual planner.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "What to do on the PC"},
                "mode": {"type": "string", "enum": ["dry-run", "background", "drive", "guide"]},
            },
            "required": ["text"],
        },
    },
    {
        "name": "freefall_windows",
        "description": "List currently visible top-level Windows applications.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "freefall_web",
        "description": "Control Chrome/Edge web pages directly via CDP (no mouse takeover): open URL, read DOM elements w1..wN & page text, click, type, back, list tabs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["open", "read", "click", "type", "back", "tabs"]},
                "url": {"type": "string"},
                "target": {"type": "string", "description": "wN id or visible label"},
                "text": {"type": "string"},
                "submit": {"type": "boolean"},
            },
            "required": ["op"],
        },
    },
    {
        "name": "freefall_stop",
        "description": "Immediately stop any running Freefall task and release held keys.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def _win32_confirm(desc: str, reason: str) -> bool:
    """MCP 模式下弹出系统级置顶确认框，确保高风险动作不被静默绕过。"""
    try:
        import ctypes
        MB_YESNO, MB_ICONWARNING, MB_TOPMOST = 0x04, 0x30, 0x40000
        IDYES = 6
        msg = f"MCP 请求执行高风险操作：\n\n{desc}\n原因：{reason}\n\n是否允许执行？"
        res = ctypes.windll.user32.MessageBoxW(0, msg, "Freefall MCP 安全确认", MB_YESNO | MB_ICONWARNING | MB_TOPMOST)
        return res == IDYES
    except Exception:
        return False


class MCPServer:
    def __init__(self, *, live: bool = False, confirm=None):
        self.s = Settings.load()
        self.s.mode = "drive" if live else "dry-run"
        self.live = live
        self.events: list[tuple[str, dict]] = []
        self.done_ev = threading.Event()
        self.confirm = confirm or _win32_confirm
        self._pending_ask: dict | None = None
        self.agent = Agent(self.s, self._on_event, self.confirm, self._mcp_ask)

    def _mcp_ask(self, question: str, options: list[str]) -> str | None:
        self._pending_ask = {"needs_input": True, "question": question, "options": options}
        return None

    def _on_event(self, kind: str, data: dict):
        self.events.append((kind, data))
        if kind == "idle":
            self.done_ev.set()

    def handle(self, req: dict) -> dict | None:
        mid = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}
        if method == "initialize":
            return self._ok(mid, {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": f"{APP_NAME}-win", "version": __version__},
            })
        if method == "notifications/initialized":
            return None
        if method == "ping":
            return self._ok(mid, {})
        if method == "tools/list":
            return self._ok(mid, {"tools": TOOLS})
        if method == "tools/call":
            return self._call(mid, params.get("name", ""), params.get("arguments") or {})
        return self._err(mid, -32601, f"Method not found: {method}")

    def _call(self, mid, name: str, args: dict) -> dict:
        try:
            if name == "freefall_windows":
                priv = (self.s.private_app or "").strip().lower()
                wins = [{"hwnd": h, "process": p, "title": t} for h, p, t in win32.list_windows(30) if not priv or priv in f"{p} {t}".lower()]
                return self._ok(mid, {"content": [{"type": "text", "text": json.dumps(wins, ensure_ascii=False, indent=2)}]})
            if name == "freefall_web":
                if (self.s.private_app or "").strip():
                    priv = self.s.private_app.strip().lower()
                    if not any(b in priv for b in ("chrome", "edge", "firefox", "browser")):
                        return self._ok(mid, {"isError": True, "content": [{"type": "text", "text": f"Private mode active: only {self.s.private_app} allowed"}]})
                from freefall_win.browser.cdp import get_browser
                op = args.get("op", "read")
                br = get_browser()
                if op == "tabs":
                    return self._ok(mid, {"content": [{"type": "text", "text": json.dumps(br.tabs(), ensure_ascii=False, indent=2)}]})
                if op == "read":
                    return self._ok(mid, {"content": [{"type": "text", "text": json.dumps(br.snapshot(), ensure_ascii=False, indent=2)}]})
                if not self.live:
                    return self._ok(mid, {"isError": True, "content": [{"type": "text", "text": "MCP started without --live; read/tabs only"}]})
                if op == "open":
                    return self._ok(mid, {"content": [{"type": "text", "text": json.dumps(br.open_url(str(args.get("url", ""))), ensure_ascii=False, indent=2)}]})
                if op == "click":
                    return self._ok(mid, {"content": [{"type": "text", "text": br.click(str(args.get("target", "")))}]})
                if op == "type":
                    return self._ok(mid, {"content": [{"type": "text", "text": br.type_text(str(args.get("target", "")), str(args.get("text", "")), bool(args.get("submit", False)))}]})
                if op == "back":
                    return self._ok(mid, {"content": [{"type": "text", "text": br.back()}]})
                return self._err(mid, -32602, f"Unknown web op: {op}")
            if name == "freefall_stop":
                self.agent.cancel("MCP stop")
                return self._ok(mid, {"content": [{"type": "text", "text": "stopped"}]})
            if name == "freefall_observe":
                ob = self.agent.observe()
                use_som = args.get("som", True)
                jpg = capture.annotate_som(ob.frame, ob.elements) if (use_som and ob.elements) else ob.frame.jpeg()
                els = [self.agent._fmt_el(e, ob.frame, "pixels") for e in ob.elements]
                meta = {
                    "mode": self.s.mode, "app": ob.app, "title": ob.title,
                    "screenshot": f"{ob.frame.width}x{ob.frame.height}",
                    "windows": ob.windows, "elements": [x for x in els if x],
                }
                return self._ok(mid, {"content": [
                    {"type": "text", "text": json.dumps(meta, ensure_ascii=False, indent=2)},
                    {"type": "image", "data": base64.b64encode(jpg).decode("ascii"), "mimeType": "image/jpeg"},
                ]})
            if name == "freefall_act":
                priv = (self.s.private_app or "").strip()
                if priv:
                    fg = win32.foreground_window()
                    if fg and not win32.is_private_allowed(fg, priv):
                        return self._ok(mid, {"isError": True, "content": [{"type": "text", "text": f"Private mode active: foreground app not in whitelist ({priv})"}]})
                lines = [str(x) for x in (args.get("lines") or [])]
                res = self.agent.run_lines(lines, task="mcp")
                return self._ok(mid, {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=2)}]})
            if name == "freefall_run_task":
                priv = (self.s.private_app or "").strip()
                if priv:
                    fg = win32.foreground_window()
                    if fg and not win32.is_private_allowed(fg, priv):
                        return self._ok(mid, {"isError": True, "content": [{"type": "text", "text": f"Private mode active: foreground app not in whitelist ({priv})"}]})
                text = str(args.get("text", "")).strip()
                if not text:
                    return self._ok(mid, {"isError": True, "content": [{"type": "text", "text": "text is required"}]})
                req_mode = args.get("mode")
                if req_mode in ("dry-run", "background", "drive", "guide"):
                    if not self.live and req_mode in ("background", "drive"):
                        return self._ok(mid, {"isError": True, "content": [{"type": "text", "text": "MCP started without --live; only dry-run/guide allowed"}]})
                    self.s.mode = req_mode
                self.events.clear()
                self.done_ev.clear()
                if not self.agent.submit(text):
                    return self._ok(mid, {"isError": True, "content": [{"type": "text", "text": "agent is busy"}]})
                self.done_ev.wait(timeout=180)
                idle = next((d for k, d in reversed(self.events) if k == "idle"), {"ok": False, "summary": "timeout"})
                steps = [d for k, d in self.events if k == "step" and d.get("status") != "run"]
                return self._ok(mid, {"content": [{"type": "text", "text": json.dumps({**idle, "steps": steps}, ensure_ascii=False, indent=2)}]})
            return self._err(mid, -32602, f"Unknown tool: {name}")
        except Exception as e:  # noqa: BLE001
            return self._ok(mid, {"isError": True, "content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}]})

    @staticmethod
    def _ok(mid, result: dict) -> dict:
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    @staticmethod
    def _err(mid, code: int, msg: str) -> dict:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": msg}}


def serve_stdio(*, live: bool = False) -> int:
    win32.enable_dpi_awareness()
    srv = MCPServer(live=live)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            continue
        resp = srv.handle(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0
