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

from freefall_win.core.config import data_dir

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
        self._fast_http = httpx.Client(timeout=0.35, trust_env=False)
        self._selected_id: str | None = None
        self._ws_loop: asyncio.AbstractEventLoop | None = None
        self._ws_thread: threading.Thread | None = None
        self._ws_pool: dict[str, object] = {}
        self._cdp_seq = 0

    def _targets(self) -> list[dict]:
        try:
            r = self._fast_http.get(f"{self._base}/json/list")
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

    def _ensure_ws_loop(self) -> asyncio.AbstractEventLoop:
        if self._ws_loop is None:
            ready = threading.Event()

            def _run():
                lp = asyncio.new_event_loop()
                asyncio.set_event_loop(lp)
                self._ws_loop = lp
                ready.set()
                lp.run_forever()

            self._ws_thread = threading.Thread(target=_run, daemon=True, name="cdp-ws")
            self._ws_thread.start()
            ready.wait(2.0)
        return self._ws_loop

    def _send_cdp(self, method: str, params: dict | None = None) -> dict:
        ws_url = self._active_ws()
        loop = self._ensure_ws_loop()
        self._cdp_seq += 1
        cid = self._cdp_seq

        async def _call():
            from websockets.asyncio.client import connect
            for attempt in range(2):
                ws = self._ws_pool.get(ws_url)
                if ws is None or getattr(ws, "state", None) is None or str(getattr(ws, "state", "")).endswith("CLOSED"):
                    ws = await connect(ws_url, max_size=16 << 20, open_timeout=3)
                    self._ws_pool[ws_url] = ws
                try:
                    await ws.send(json.dumps({"id": cid, "method": method, "params": params or {}}))
                    for _ in range(80):
                        raw = await asyncio.wait_for(ws.recv(), timeout=8)
                        msg = json.loads(raw)
                        if msg.get("id") == cid:
                            if "error" in msg:
                                raise RuntimeError(str(msg["error"]))
                            return msg.get("result") or {}
                    raise TimeoutError("CDP timeout")
                except Exception:
                    self._ws_pool.pop(ws_url, None)
                    try:
                        await ws.close()
                    except Exception:
                        pass
                    if attempt == 1:
                        raise
            raise TimeoutError("CDP timeout")

        return asyncio.run_coroutine_threadsafe(_call(), loop).result(timeout=12.0)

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
                "source": "cdp",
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
            prev_id = self._selected_id
            if prev_id and prev_id != tid:
                # 清除旧标签页边框放到后台异步执行，不阻塞当前标签切换
                def _clear_old(old_tid=prev_id):
                    try:
                        targets_now = self._normal_targets()
                        old_t = next((x for x in targets_now if x.get("id") == old_tid), None)
                        if old_t and old_t.get("webSocketDebuggerUrl"):
                            loop = self._ensure_ws_loop()
                            async def _clr():
                                from websockets.asyncio.client import connect
                                async with connect(old_t["webSocketDebuggerUrl"], open_timeout=1.0, proxy=None) as ws:
                                    await ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate", "params": {"expression": _js_control_overlay(False, "")}}))
                            asyncio.run_coroutine_threadsafe(_clr(), loop)
                    except Exception:
                        pass
                threading.Thread(target=_clear_old, daemon=True).start()
            self._selected_id = tid
            if tid:
                try:
                    self._http.get(f"{self._base}/json/activate/{tid}")
                except Exception:
                    pass
            # 注入蓝色控制边框放到后台执行，主路径零等待立刻返回标签基本信息
            def _mark_active():
                try:
                    self._eval(_js_control_overlay(True, "freefall-win 正在控制..."))
                except Exception:
                    pass
            threading.Thread(target=_mark_active, daemon=True).start()
            return {"url": chosen.get("url", ""), "title": chosen.get("title", ""), "elements": [], "text": ""}

    def open_url(self, url: str) -> dict:
        if not url.startswith(("http://", "https://", "about:")):
            url = "https://" + url
        with self._lock:
            if not self.ensure_running(url):
                raise RuntimeError("未找到本机 Chrome 或 Edge 浏览器")
            self._send_cdp("Page.navigate", {"url": url})
            snap = {"url": url, "title": "", "elements": [], "text": ""}
            for _ in range(45):
                time.sleep(0.08)
                try:
                    if self._eval("document.readyState") in ("interactive", "complete"):
                        snap = self._eval(_JS_SNAPSHOT) or snap
                        if len(snap.get("elements") or []) >= 2 or len(snap.get("text") or "") >= 80:
                            break
                except Exception:
                    pass
            return snap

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
              el.scrollIntoView({{block: 'center', behavior: 'instant'}});
              if (window.__ffMoveCursorToEl) window.__ffMoveCursorToEl(el);
              el.click();
              return 'ok';
            }})()"""
            res = self._eval(js)
            if res != "ok":
                return f"error: 网页中找不到元素「{target}」"
            time.sleep(0.05)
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
              el.scrollIntoView({{block: 'center', behavior: 'instant'}});
              if (window.__ffMoveCursorToEl) window.__ffMoveCursorToEl(el);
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
            time.sleep(0.04)
            return "ok"

    def back(self) -> str:
        with self._lock:
            self._eval("history.back()")
            time.sleep(0.08)
            return "ok"

    def scroll(self, direction: str = "down", amount: int = 0) -> str:
        d = json.dumps((direction or "down").lower())
        px = int(amount or 0)
        with self._lock:
            self._eval(f"""(() => {{
              const d = {d}, px = {px} || Math.round(window.innerHeight * 0.72);
              if (d === 'top') window.scrollTo({{top:0, behavior:'instant'}});
              else if (d === 'bottom') window.scrollTo({{top:document.documentElement.scrollHeight, behavior:'instant'}});
              else if (d === 'up') window.scrollBy({{top:-px, behavior:'instant'}});
              else window.scrollBy({{top:px, behavior:'instant'}});
            }})()""")
            return "ok"

    def wait_for(self, target: str, timeout_ms: int = 5000) -> str:
        q = json.dumps((target or "").lower())
        deadline = time.monotonic() + max(0.2, timeout_ms / 1000.0)
        with self._lock:
            while time.monotonic() < deadline:
                found = self._eval(f"(() => (document.body ? document.body.innerText : '').toLowerCase().includes({q}))()")
                if found:
                    return "ok"
                time.sleep(0.08)
            return "timeout"

    def press_key(self, key: str = "Enter") -> str:
        k = json.dumps(key or "Enter")
        with self._lock:
            self._eval(f"""(() => {{
              const el = document.activeElement || document.body;
              if (!el) return;
              el.dispatchEvent(new KeyboardEvent('keydown', {{key:{k}, code:{k}, bubbles:true, cancelable:true}}));
              el.dispatchEvent(new KeyboardEvent('keyup', {{key:{k}, code:{k}, bubbles:true}}));
            }})()""")
            return "ok"

    def set_control_indicator(self, active: bool, label: str = "freefall-win 正在控制...") -> None:
        if not self._targets():
            return
        try:
            with self._lock:
                self._eval(_js_control_overlay(active, label))
        except Exception:
            pass


class BrowserController:
    """统一浏览器控制器：自动协同 CDP（直连/托管）与 Chrome/Edge 扩展通道（日常浏览器免 9222 端口）。"""

    def __init__(self, cdp: BrowserCDP | None = None, ext=None):
        from freefall_win.browser.bridge import get_bridge
        self.cdp = cdp or BrowserCDP()
        self.ext = ext or get_bridge()
        self._channel: str | None = None  # "cdp" | "ext" | None
        self._tabs_cache: list[dict] = []
        self._tabs_cache_t: float = 0.0
        self._tabs_lock = threading.Lock()

    def _pick_channel(self, prefer_launch_cdp: bool = False) -> str | None:
        if self._channel == "ext" and self.ext.is_connected():
            return "ext"
        if self._channel == "cdp" and self.cdp.is_running():
            return "cdp"
        if self.cdp.is_running():
            self._channel = "cdp"
            return "cdp"
        if self.ext.is_connected():
            self._channel = "ext"
            return "ext"
        if prefer_launch_cdp:
            self._channel = "cdp"
            return "cdp"
        return None

    def tabs(self, use_cache: bool = False, max_age: float = 0.8) -> list[dict]:
        now = time.monotonic()
        if use_cache and self._tabs_cache and (now - self._tabs_cache_t) <= max_age:
            return [dict(t) for t in self._tabs_cache]
        ext_connected = self.ext.is_connected()
        ext_tabs: list[dict] = []
        cdp_tabs: list[dict] = []
        if ext_connected:
            # 并行拉取扩展和 CDP 标签页，且 CDP 直接调用 tabs() 不再重复请求 is_running()
            import concurrent.futures as _cf
            with _cf.ThreadPoolExecutor(max_workers=2) as pool:
                f_ext = pool.submit(self.ext.tabs)
                f_cdp = pool.submit(self.cdp.tabs)
                try:
                    ext_tabs = f_ext.result(timeout=1.0)
                except Exception:
                    ext_tabs = []
                try:
                    cdp_tabs = f_cdp.result(timeout=0.5)
                except Exception:
                    cdp_tabs = []
        else:
            cdp_tabs = self.cdp.tabs()
        merged = ext_tabs + cdp_tabs
        cur_ch = self._channel or ("cdp" if cdp_tabs else ("ext" if ext_tabs else None))
        for i, t in enumerate(merged, 1):
            t["index"] = i
            t["active"] = bool(t.get("active")) and (t.get("source") == cur_ch)
        with self._tabs_lock:
            self._tabs_cache = [dict(t) for t in merged]
            self._tabs_cache_t = time.monotonic()
        return merged

    def cached_tabs(self) -> list[dict]:
        with self._tabs_lock:
            return [dict(t) for t in self._tabs_cache]

    def refresh_tabs_async(self, on_done=None) -> None:
        def _run():
            res = self.tabs(use_cache=False)
            if on_done:
                try:
                    on_done(res)
                except Exception:
                    pass
        threading.Thread(target=_run, daemon=True).start()

    def select_tab(self, query: str) -> dict:
        q = (query or "").strip()
        if q.startswith("ext:"):
            self._channel = "ext"
            return self.ext.select_tab(q[4:])
        if q.startswith("cdp:"):
            self._channel = "cdp"
            return self.cdp.select_tab(q[4:])
        all_tabs = self.tabs()
        if not all_tabs:
            raise RuntimeError("未检测到已打开的浏览器标签页（请启动 CDP 浏览器或在日常浏览器启用 Freefall 扩展）")
        chosen = None
        idx_str = q.lstrip("tT#")
        if idx_str.isdigit():
            idx = int(idx_str) - 1
            if 0 <= idx < len(all_tabs):
                chosen = all_tabs[idx]
        if chosen is None:
            ql = q.lower()
            for t in all_tabs:
                if t.get("id") == q or ql in (t.get("title", "") + " " + t.get("url", "")).lower():
                    chosen = t
                    break
        if chosen is None:
            raise RuntimeError(f"未找到匹配的标签页: {query}")
        src = chosen.get("source") or "cdp"
        self._channel = src
        target_id = str(chosen.get("id") or q)
        return self.ext.select_tab(target_id) if src == "ext" else self.cdp.select_tab(target_id)

    def open_url(self, url: str) -> dict:
        ch = self._pick_channel(prefer_launch_cdp=True)
        return self.ext.open_url(url) if ch == "ext" else self.cdp.open_url(url)

    def snapshot(self) -> dict:
        ch = self._pick_channel(False)
        if ch == "ext":
            return self.ext.snapshot()
        if ch == "cdp":
            return self.cdp.snapshot()
        return {"url": "", "title": "", "elements": [], "text": ""}

    def click(self, target: str) -> str:
        ch = self._pick_channel(False)
        return self.ext.click(target) if ch == "ext" else self.cdp.click(target)

    def type_text(self, target: str, text: str, submit: bool = False, replace: bool = False) -> str:
        ch = self._pick_channel(False)
        return self.ext.type_text(target, text, submit=submit, replace=replace) if ch == "ext" else self.cdp.type_text(target, text, submit=submit, replace=replace)

    def back(self) -> str:
        ch = self._pick_channel(False)
        return self.ext.back() if ch == "ext" else self.cdp.back()

    def scroll(self, direction: str = "down", amount: int = 0) -> str:
        ch = self._pick_channel(False)
        return self.ext.scroll(direction, amount) if ch == "ext" else self.cdp.scroll(direction, amount)

    def wait_for(self, target: str, timeout_ms: int = 5000) -> str:
        ch = self._pick_channel(False)
        return self.ext.wait_for(target, timeout_ms) if ch == "ext" else self.cdp.wait_for(target, timeout_ms)

    def press_key(self, key: str = "Enter") -> str:
        ch = self._pick_channel(False)
        return self.ext.press_key(key) if ch == "ext" else self.cdp.press_key(key)

    def set_control_indicator(self, active: bool, label: str = "freefall-win 正在控制...") -> None:
        ch = self._pick_channel(False)
        if ch == "ext":
            self.ext.set_control_indicator(active, label)
        elif ch == "cdp":
            self.cdp.set_control_indicator(active, label)


def _js_control_overlay(active: bool, label: str) -> str:
    if not active:
        return "(() => { const el = document.getElementById('__ff_control_overlay'); if (el) el.remove(); return 'off'; })()"
    lbl = json.dumps(label or "freefall-win 正在控制...", ensure_ascii=False)
    return f"""(() => {{
      const ID = '__ff_control_overlay', STYLE_ID = '__ff_control_style';
      if (!document.getElementById(STYLE_ID)) {{
        const st = document.createElement('style');
        st.id = STYLE_ID;
        st.textContent = `@keyframes __ff_border_pulse {{ 0%,100% {{ border-color: rgba(56,189,248,0.95); box-shadow: inset 0 0 18px rgba(37,99,235,0.65); }} 50% {{ border-color: rgba(37,99,235,0.45); box-shadow: inset 0 0 8px rgba(56,189,248,0.28); }} }} @keyframes __ff_dot_blink {{ 0%,100% {{ opacity:1; transform:scale(1); }} 50% {{ opacity:0.45; transform:scale(0.8); }} }} @keyframes __ff_cursor_ripple {{ 0% {{ transform:scale(0.45); opacity:0.95; }} 100% {{ transform:scale(1.75); opacity:0; }} }}`;
        (document.head || document.documentElement).appendChild(st);
      }}
      let root = document.getElementById(ID);
      if (!root) {{
        root = document.createElement('div');
        root.id = ID;
        root.style.cssText = 'position:fixed;inset:0;z-index:2147483646;pointer-events:none;box-sizing:border-box;border:3px solid rgba(56,189,248,0.95);animation:__ff_border_pulse 1.3s ease-in-out infinite;display:flex;justify-content:center;align-items:flex-start;';
        const pill = document.createElement('div');
        pill.style.cssText = 'margin-top:6px;padding:4px 14px;border-radius:999px;background:linear-gradient(90deg,rgba(14,165,233,0.92),rgba(37,99,235,0.92));color:#fff;font:600 12px/1.4 "Microsoft YaHei UI",system-ui,sans-serif;box-shadow:0 4px 14px rgba(14,165,233,0.45);display:flex;align-items:center;gap:7px;';
        const dot = document.createElement('span');
        dot.style.cssText = 'width:7px;height:7px;border-radius:50%;background:#e0f2fe;animation:__ff_dot_blink 1s ease-in-out infinite;';
        const txt = document.createElement('span');
        txt.id = '__ff_control_text';
        pill.appendChild(dot); pill.appendChild(txt); root.appendChild(pill);
        const cur = document.createElement('div');
        cur.id = '__ff_virtual_cursor';
        cur.style.cssText = `position:fixed;left:0;top:0;width:26px;height:26px;pointer-events:none;z-index:2147483647;transform:translate3d(${{Math.round(window.innerWidth/2)}}px,${{Math.round(window.innerHeight/2)}}px,0);transition:transform 0.22s cubic-bezier(0.22,1,0.36,1),opacity 0.2s;filter:drop-shadow(0 3px 8px rgba(14,165,233,0.65));opacity:0.92;`;
        const ns = 'http://www.w3.org/2000/svg';
        const svg = document.createElementNS(ns, 'svg');
        svg.setAttribute('viewBox', '0 0 24 24'); svg.setAttribute('width', '24'); svg.setAttribute('height', '24');
        const p = document.createElementNS(ns, 'path');
        p.setAttribute('d', 'M3 2L20 11L12 13.5L9.5 21L3 2Z');
        p.setAttribute('fill', '#22d3ee'); p.setAttribute('stroke', '#ffffff'); p.setAttribute('stroke-width', '1.6'); p.setAttribute('stroke-linejoin', 'round');
        svg.appendChild(p); cur.appendChild(svg); root.appendChild(cur);
        window.__ffMoveCursorToEl = (el) => {{
          if (!el || !el.getBoundingClientRect) return;
          const r = el.getBoundingClientRect();
          const cx = Math.max(8, Math.min(window.innerWidth - 24, Math.round(r.left + r.width/2)));
          const cy = Math.max(8, Math.min(window.innerHeight - 24, Math.round(r.top + r.height/2)));
          const c = document.getElementById('__ff_virtual_cursor');
          if (c) {{ c.style.opacity = '1'; c.style.transform = `translate3d(${{cx}}px,${{cy}}px,0)`; }}
          const rp = document.createElement('div');
          rp.style.cssText = `position:fixed;left:${{cx-12}}px;top:${{cy-12}}px;width:24px;height:24px;border-radius:50%;border:2px solid #38bdf8;background:rgba(56,189,248,0.22);pointer-events:none;z-index:2147483647;animation:__ff_cursor_ripple 0.42s ease-out forwards;`;
          (document.body || document.documentElement).appendChild(rp);
          setTimeout(() => rp.remove(), 440);
        }};
        (document.body || document.documentElement).appendChild(root);
      }}
      const txtEl = document.getElementById('__ff_control_text');
      if (txtEl) txtEl.textContent = {lbl};
      return 'on';
    }})()"""


_browser: BrowserController | None = None


def get_browser() -> BrowserController:
    global _browser
    if _browser is None:
        _browser = BrowserController()
    return _browser
