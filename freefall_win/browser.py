"""轻量级 Chrome / Edge CDP（Chrome DevTools Protocol）网页通道。

参考 Slipwing 的双通道工作流：
- 网页任务不再靠截屏猜像素，直接通过 CDP 操作 DOM（不抢鼠标、毫秒级读取与点击）
- 优先连接本机已开启 `--remote-debugging-port=9222` 的 Chrome/Edge；
  若未开启，自动以独立持久化配置目录（保留你的登录态，不与日常浏览器冲突）拉起 Chrome/Edge。
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import httpx

from .config import data_dir

CDP_PORT = int(os.environ.get("FREEFALL_CDP_PORT", "9222"))

_JS_SNAPSHOT = r"""(() => {
  const sel = 'a[href],button,input:not([type=hidden]),textarea,select,[role=button],[role=link],[role=textbox],[contenteditable="true"]';
  const els = Array.from(document.querySelectorAll(sel));
  window.__ff_els = [];
  const out = [];
  for (const el of els) {
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4 || r.bottom < 0 || r.top > window.innerHeight * 1.5) continue;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' || st.opacity === '0') continue;
    const idx = window.__ff_els.length + 1;
    window.__ff_els.push(el);
    const tag = el.tagName.toLowerCase();
    const role = el.getAttribute('role') || (tag === 'a' ? 'link' : tag === 'textarea' || tag === 'input' ? (el.type || 'input') : tag);
    const label = (el.getAttribute('aria-label') || el.placeholder || el.innerText || el.value || el.title || '').replace(/\s+/g, ' ').trim().slice(0, 60);
    if (!label && !['input', 'textarea', 'textbox', 'search', 'text'].includes(role)) continue;
    out.push(`w${idx} ${role} "${label}"`);
    if (out.length >= 60) break;
  }
  const bodyText = (document.body ? document.body.innerText : '').replace(/\s+/g, ' ').trim().slice(0, 1500);
  return { title: document.title || '', url: location.href, elements: out, text: bodyText };
})()"""


def _find_browser_exe() -> str | None:
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    for p in candidates:
        if p and os.path.exists(p):
            return p
    for name in ("chrome", "msedge"):
        hit = shutil.which(name)
        if hit:
            return hit
    return None


class BrowserCDP:
    """同步外观的轻量 CDP 客户端（内部按调用执行短暂 asyncio WebSocket，线程安全、零常驻泄漏）。"""

    def __init__(self, port: int = CDP_PORT):
        self.port = port
        self._base = f"http://127.0.0.1:{port}"
        self._lock = threading.Lock()
        self._http = httpx.Client(timeout=5.0, trust_env=False)
        self._selected_id: str | None = None

    def _targets(self) -> list[dict]:
        try:
            r = self._http.get(f"{self._base}/json/list")
            if r.status_code == 200:
                return [t for t in r.json() if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
        except Exception:
            pass
        return []

    def is_running(self) -> bool:
        return bool(self._targets())

    def ensure_running(self, initial_url: str = "about:blank") -> bool:
        if self._targets():
            return True
        exe = _find_browser_exe()
        if not exe:
            return False
        profile = data_dir() / "browser-profile"
        profile.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(
            [
                exe,
                f"--remote-debugging-port={self.port}",
                f"--user-data-dir={profile}",
                "--no-first-run",
                "--no-default-browser-check",
                initial_url,
            ],
            creationflags=0x08000000,
        )
        for _ in range(40):
            time.sleep(0.15)
            if self._targets():
                return True
        return False

    def _normal_targets(self) -> list[dict]:
        targets = self._targets()
        normal = [t for t in targets if not t.get("url", "").startswith(("devtools://", "chrome-extension://", "edge://"))]
        return normal or targets

    def _active_target(self) -> dict:
        targets = self._normal_targets()
        if not targets:
            raise RuntimeError("浏览器未连接 CDP，请先 web open 打开网页")
        if self._selected_id:
            for t in targets:
                if t.get("id") == self._selected_id:
                    return t
        self._selected_id = targets[0].get("id")
        return targets[0]

    def _active_ws(self) -> str:
        return self._active_target()["webSocketDebuggerUrl"]

    def _send_cdp(self, method: str, params: dict | None = None) -> dict:
        ws_url = self._active_ws()

        async def _call():
            from websockets.asyncio.client import connect
            async with connect(ws_url, max_size=16 << 20, open_timeout=5) as ws:
                await ws.send(json.dumps({"id": 1, "method": method, "params": params or {}}))
                for _ in range(50):
                    raw = await asyncio.wait_for(ws.recv(), timeout=8)
                    msg = json.loads(raw)
                    if msg.get("id") == 1:
                        if "error" in msg:
                            raise RuntimeError(str(msg["error"]))
                        return msg.get("result") or {}
                raise TimeoutError("CDP timeout")

        return asyncio.run(_call())

    def _eval(self, expr: str):
        res = self._send_cdp("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
        if res.get("exceptionDetails"):
            raise RuntimeError(res["exceptionDetails"].get("text") or "JS error")
        return (res.get("result") or {}).get("value")

    # ------------------------------------------------------------ 公开动作
    def tabs(self) -> list[dict]:
        targets = self._normal_targets()
        cur = self._selected_id or (targets[0].get("id") if targets else None)
        return [
            {
                "id": t.get("id", ""),
                "index": i + 1,
                "title": t.get("title", ""),
                "url": t.get("url", ""),
                "active": t.get("id") == cur,
            }
            for i, t in enumerate(targets)
        ]

    def select_tab(self, query: str) -> dict:
        """按序号(1/2/t1)、targetId 或标题/URL 关键词激活并锁定浏览器标签页。"""
        q = (query or "").strip()
        with self._lock:
            targets = self._normal_targets()
            if not targets:
                raise RuntimeError("未检测到已打开的浏览器标签页")
            chosen = None
            idx_str = q.lstrip("tT#")
            if idx_str.isdigit():
                idx = int(idx_str) - 1
                if 0 <= idx < len(targets):
                    chosen = targets[idx]
            if chosen is None:
                ql = q.lower()
                for t in targets:
                    if t.get("id") == q or ql in (t.get("title", "") + " " + t.get("url", "")).lower():
                        chosen = t
                        break
            if chosen is None:
                raise RuntimeError(f"未找到匹配的标签页: {query}")
            tid = chosen.get("id", "")
            self._selected_id = tid
            if tid:
                try:
                    self._http.get(f"{self._base}/json/activate/{tid}")
                except Exception:
                    pass
            return self._eval(_JS_SNAPSHOT) or {"url": chosen.get("url", ""), "title": chosen.get("title", ""), "elements": [], "text": ""}

    def open_url(self, url: str) -> dict:
        if not url.startswith(("http://", "https://", "about:")):
            url = "https://" + url
        with self._lock:
            if not self.ensure_running(url):
                raise RuntimeError("未找到本机 Chrome 或 Edge 浏览器")
            self._send_cdp("Page.navigate", {"url": url})
            time.sleep(0.9)
            return self._eval(_JS_SNAPSHOT) or {"url": url, "title": "", "elements": [], "text": ""}

    def snapshot(self) -> dict:
        with self._lock:
            if not self._targets():
                return {"url": "", "title": "", "elements": [], "text": ""}
            return self._eval(_JS_SNAPSHOT) or {"url": "", "title": "", "elements": [], "text": ""}

    def click(self, target: str) -> str:
        with self._lock:
            js = f"""(() => {{
              const t = {json.dumps(target)};
              let el = null;
              const m = /^w(\\d+)$/i.exec(t.trim());
              if (m && window.__ff_els) el = window.__ff_els[parseInt(m[1], 10) - 1];
              if (!el) {{
                const q = t.toLowerCase();
                el = (window.__ff_els || []).find(e => ((e.innerText || e.getAttribute('aria-label') || e.placeholder || '') + '').toLowerCase().includes(q));
              }}
              if (!el) return 'not_found';
              el.scrollIntoView({{block: 'center'}});
              el.click();
              return 'ok';
            }})()"""
            res = self._eval(js)
            if res != "ok":
                return f"error: 网页中找不到元素「{target}」"
            time.sleep(0.3)
            return "ok"

    def type_text(self, target: str, text: str, submit: bool = False, replace: bool = False) -> str:
        with self._lock:
            js = f"""(() => {{
              const t = {json.dumps(target)};
              const val = {json.dumps(text)};
              const submit = {json.dumps(bool(submit))};
              const replace = {json.dumps(bool(replace))};
              let el = null;
              const m = /^w(\\d+)$/i.exec(t.trim());
              if (m && window.__ff_els) el = window.__ff_els[parseInt(m[1], 10) - 1];
              if (!el) {{
                const q = t.toLowerCase();
                el = (window.__ff_els || []).find(e => ((e.placeholder || e.getAttribute('aria-label') || e.innerText || '') + '').toLowerCase().includes(q));
              }}
              if (!el) return 'not_found';
              el.scrollIntoView({{block: 'center'}});
              el.focus();
              if (el.isContentEditable) {{
                const cur = el.innerText || '';
                const nextVal = replace ? val : (cur ? cur + val : val);
                el.innerText = nextVal;
                el.dispatchEvent(new InputEvent('input', {{bubbles: true, data: nextVal}}));
              }} else {{
                const cur = el.value || '';
                const nextVal = replace ? val : (cur ? cur + val : val);
                const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
                const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
                if (setter) setter.call(el, nextVal); else el.value = nextVal;
                el.dispatchEvent(new Event('input', {{bubbles: true}}));
                el.dispatchEvent(new Event('change', {{bubbles: true}}));
              }}
              if (submit) {{
                const form = el.closest('form');
                if (form) form.requestSubmit ? form.requestSubmit() : form.submit();
                else el.dispatchEvent(new KeyboardEvent('keydown', {{key: 'Enter', code: 'Enter', keyCode: 13, bubbles: true}}));
              }}
              return 'ok';
            }})()"""
            res = self._eval(js)
            if res != "ok":
                return f"error: 网页中找不到输入框「{target}」"
            time.sleep(0.2)
            return "ok"

    def back(self) -> str:
        with self._lock:
            self._eval("history.back()")
            time.sleep(0.4)
            return "ok"


_browser: BrowserCDP | None = None


def get_browser() -> BrowserCDP:
    global _browser
    if _browser is None:
        _browser = BrowserCDP()
    return _browser
