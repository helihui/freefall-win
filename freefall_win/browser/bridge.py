"""Chrome / Edge 扩展本地 WebSocket 桥接服务（支持免 --remote-debugging-port 控制日常浏览器）。"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import os
import threading
import time
from typing import Any

EXT_PORT = int(os.environ.get("FREEFALL_EXT_PORT", "19222"))


class ExtensionBridge:
    def __init__(self, port: int = EXT_PORT):
        self.port = port
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._ws = None
        self._pending: dict[int, concurrent.futures.Future] = {}
        self._seq = 0
        self._lock = threading.Lock()
        self._started = False

    def ensure_started(self) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True
            self._thread = threading.Thread(target=self._run_loop, daemon=True, name="ext-bridge")
            self._thread.start()
        self._ready.wait(2.0)

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._serve())
        except Exception:
            self._ready.set()

    async def _serve(self) -> None:
        from websockets.asyncio.server import serve

        async def _handler(ws):
            self._ws = ws
            try:
                async for raw in ws:
                    try:
                        msg = json.loads(raw)
                    except Exception:
                        continue
                    if not isinstance(msg, dict):
                        continue
                    if msg.get("type") == "heartbeat":
                        continue
                    rid = msg.get("id")
                    fut = self._pending.pop(rid, None)
                    if fut and not fut.done():
                        if "error" in msg and msg["error"]:
                            fut.set_exception(RuntimeError(str(msg["error"])))
                        else:
                            fut.set_result(msg.get("result"))
            finally:
                if self._ws is ws:
                    self._ws = None
                for rid, fut in list(self._pending.items()):
                    if not fut.done():
                        fut.set_exception(RuntimeError("浏览器扩展连接已断开"))
                    self._pending.pop(rid, None)

        try:
            async with serve(_handler, "127.0.0.1", self.port):
                self._ready.set()
                await asyncio.Future()
        except OSError:
            self._ready.set()

    def is_connected(self) -> bool:
        self.ensure_started()
        return self._ws is not None

    def call(self, method: str, params: dict | None = None, timeout: float = 10.0) -> Any:
        self.ensure_started()
        ws = self._ws
        loop = self._loop
        if ws is None or loop is None:
            raise RuntimeError("浏览器扩展未连接，请确认已在 Chrome/Edge 加载 browser_extension 扩展")
        with self._lock:
            self._seq += 1
            rid = self._seq
            fut: concurrent.futures.Future = concurrent.futures.Future()
            self._pending[rid] = fut
        payload = json.dumps({"id": rid, "method": method, "params": params or {}})

        async def _send():
            await ws.send(payload)

        try:
            asyncio.run_coroutine_threadsafe(_send(), loop).result(timeout=3.0)
            return fut.result(timeout=timeout)
        except Exception:
            self._pending.pop(rid, None)
            raise

    # ---------------- 统一浏览器接口 ----------------
    def tabs(self) -> list[dict]:
        if not self.is_connected():
            return []
        try:
            res = self.call("tabs", timeout=0.9) or {}
            return list(res.get("tabs") or [])
        except Exception:
            return []

    def select_tab(self, query: str) -> dict:
        return self.call("select_tab", {"query": query}, timeout=8.0) or {}

    def open_url(self, url: str) -> dict:
        return self.call("open_url", {"url": url}, timeout=12.0) or {}

    def snapshot(self) -> dict:
        return self.call("snapshot", timeout=6.0) or {"url": "", "title": "", "elements": [], "text": ""}

    def click(self, target: str) -> str:
        return str(self.call("click", {"target": target}, timeout=6.0) or "error")

    def type_text(self, target: str, text: str, submit: bool = False, replace: bool = False) -> str:
        return str(self.call("type_text", {"target": target, "text": text, "submit": submit, "replace": replace}, timeout=6.0) or "error")

    def back(self) -> str:
        return str(self.call("back", timeout=6.0) or "ok")

    def scroll(self, direction: str = "down", amount: int = 0) -> str:
        return str(self.call("scroll", {"direction": direction, "amount": amount}, timeout=5.0) or "ok")

    def wait_for(self, target: str, timeout_ms: int = 5000) -> str:
        return str(self.call("wait_for", {"target": target, "timeoutMs": timeout_ms}, timeout=max(3.0, timeout_ms / 1000.0 + 1.0)) or "ok")

    def press_key(self, key: str = "Enter") -> str:
        return str(self.call("press_key", {"key": key}, timeout=4.0) or "ok")

    def set_control_indicator(self, active: bool, label: str = "freefall-win 正在控制...") -> None:
        if not self.is_connected():
            return
        try:
            self.call("set_control_indicator", {"active": active, "label": label}, timeout=3.0)
        except Exception:
            pass


_BRIDGE = ExtensionBridge()


def get_bridge() -> ExtensionBridge:
    return _BRIDGE
