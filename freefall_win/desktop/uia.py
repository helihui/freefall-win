"""UI Automation（Windows 的无障碍树）：列出前台窗口可交互元素 #N，按元素精确操作，不靠猜像素。

所有 COM 调用都在一个专用线程里执行（COM 套间要求），对外是同步函数。
一次 FindAllBuildCache 跨进程拿全部属性，几十毫秒级。
"""
from __future__ import annotations

import concurrent.futures as cf
import ctypes
import threading
import time
from dataclasses import dataclass, field

ROLES = {
    50000: "button", 50002: "checkbox", 50003: "combobox", 50004: "edit", 50005: "link",
    50007: "listitem", 50011: "menuitem", 50013: "radio", 50015: "slider", 50016: "spinner",
    50019: "tab", 50024: "treeitem", 50025: "custom", 50031: "splitbutton", 50029: "dataitem",
    50030: "document", 50010: "menubaritem",
}
_TEXT_ROLES = {"edit", "combobox", "document"}
_NAMELESS_OK = _TEXT_ROLES

P_RECT, P_TYPE, P_NAME, P_ENABLED, P_OFFSCREEN, P_PASSWORD, P_VALUE, P_HASKB = (
    30001, 30003, 30005, 30010, 30022, 30019, 30045, 30008)

MAX_ELEMENTS = 110


@dataclass
class Element:
    id: int
    role: str
    name: str
    rect: tuple[int, int, int, int]  # 屏幕物理像素 left, top, w, h
    value: str = ""
    password: bool = False
    ref: object = field(default=None, repr=False, compare=False)
    focused: bool = False

    @property
    def center(self) -> tuple[int, int]:
        l, t, w, h = self.rect
        return l + w // 2, t + h // 2


class StaleTarget(RuntimeError):
    pass


class _UIA:
    def __init__(self):
        self.pool = cf.ThreadPoolExecutor(1, thread_name_prefix="uia", initializer=self._init)
        self.ok = True
        self._ready = threading.Event()

    def _init(self):
        import comtypes
        import comtypes.client
        try:
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        except OSError:
            pass  # import comtypes 时已初始化过本线程
        try:
            import uiautomation  # noqa: F401  确保 comtypes.gen.UIAutomationClient 已生成
            from comtypes.gen import UIAutomationClient as U
            self.U = U
            self.auto = comtypes.client.CreateObject(U.CUIAutomation, interface=U.IUIAutomation)
            self._build()
        except Exception:
            self.ok = False
        self._ready.set()

    def _build(self):
        U, a = self.U, self.auto
        req = a.CreateCacheRequest()
        for p in (P_RECT, P_TYPE, P_NAME, P_ENABLED, P_PASSWORD, P_VALUE, P_HASKB):
            req.AddProperty(p)
        self.req = req
        conds = [a.CreatePropertyCondition(P_TYPE, t) for t in ROLES]
        arr = (ctypes.POINTER(U.IUIAutomationCondition) * len(conds))(*conds)
        any_type = a.CreateOrConditionFromNativeArray(arr, len(conds))
        on = a.CreatePropertyCondition(P_OFFSCREEN, False)
        self.cond = a.CreateAndCondition(any_type, on)

    def run(self, fn, *args, timeout: float = 3.0):
        return self.pool.submit(fn, *args).result(timeout=timeout)


_uia: _UIA | None = None
_lock = threading.Lock()


def _get() -> _UIA:
    global _uia
    with _lock:
        if _uia is None:
            _uia = _UIA()
    return _uia


def warmup() -> None:
    try:
        _get().run(lambda: None, timeout=10)
    except Exception:
        pass


# ---------------------------------------------------------------- Chromium / Electron / WebView2 唤醒
_woken_hwnds: set[int] = set()
_WOKEN_MAX = 128


def wake_chromium_accessibility(hwnd: int) -> bool:
    """向 Chromium/Electron/WebView2 窗口发送屏幕阅读器蜜罐 WM_GETOBJECT(1)，无需重启即可唤醒完整 UIA 树。"""
    if not hwnd or hwnd in _woken_hwnds:
        return False
    try:
        import ctypes
        import ctypes.wintypes as wt
        user32 = ctypes.windll.user32
        buf = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(hwnd, buf, 128)
        cls_name = buf.value or ""
        is_chromium = any(k in cls_name for k in ("Chrome_WidgetWin", "Chrome_RenderWidgetHostHWND", "WebView", "Electron"))
        if not is_chromium:
            # 进程名兜底检查（如 Code.exe / msedge.exe / WeChat / Notion 等）
            from freefall_win.desktop import win32
            pid = win32.window_pid(hwnd)
            proc = (win32._proc_name(pid) if pid else "").lower()
            is_chromium = any(k in proc for k in ("chrome", "msedge", "brave", "electron", "code", "cursor", "discord", "slack", "notion", "obsidian", "wechat", "weixin"))
        if not is_chromium:
            return False

        def _ping(h: int):
            res = ctypes.c_size_t(0)
            # LPARAM(1): Chromium screen-reader honeypot; LPARAM(-4): OBJID_CLIENT
            user32.SendMessageTimeoutW(h, 0x003D, 0, 1, 0x0002, 40, ctypes.byref(res))
            user32.SendMessageTimeoutW(h, 0x003D, 0, -4, 0x0002, 40, ctypes.byref(res))

        _ping(hwnd)
        WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

        def _enum_cb(ch, _lp):
            cbuf = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(ch, cbuf, 128)
            cn = cbuf.value or ""
            if "Chrome_RenderWidgetHostHWND" in cn or "WebView" in cn or "Intermediate D3D Window" in cn:
                _ping(ch)
            return True

        user32.EnumChildWindows(hwnd, WNDENUMPROC(_enum_cb), 0)
        if len(_woken_hwnds) >= _WOKEN_MAX:
            _woken_hwnds.clear()
        _woken_hwnds.add(hwnd)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- 元素表

def _elements_impl(hwnd: int, clip: tuple[int, int, int, int] | None) -> list[Element]:
    u = _get()
    if not u.ok or not hwnd:
        return []
    newly_woken = wake_chromium_accessibility(hwnd)
    root = u.auto.ElementFromHandle(hwnd)
    found = root.FindAllBuildCache(4, u.cond, u.req)  # TreeScope_Descendants
    if newly_woken and found.Length <= 2:
        time.sleep(0.04)
        found = root.FindAllBuildCache(4, u.cond, u.req)
    out: list[Element] = []
    n = found.Length
    for i in range(n):
        el = found.GetElement(i)
        try:
            r = el.CachedBoundingRectangle
            w, h = r.right - r.left, r.bottom - r.top
            if w < 4 or h < 4:
                continue
            if clip is not None:
                cl, ct, cw, ch = clip
                cx, cy = r.left + w // 2, r.top + h // 2
                if not (cl <= cx < cl + cw and ct <= cy < ct + ch):
                    continue
            if not el.CachedIsEnabled:
                continue
            role = ROLES.get(el.CachedControlType, "")
            name = (el.CachedName or "").strip().replace("\n", " ")
            if not name and role not in _NAMELESS_OK:
                continue
            if role == "custom" and (w > 600 or h > 180 or w < 10 or h < 10):
                continue
            pw = bool(el.CachedIsPassword)
            focused = False
            try:
                focused = bool(el.CachedHasKeyboardFocus)
            except Exception:
                focused = False
            value = ""
            if role in _TEXT_ROLES and not pw:
                try:
                    value = (el.GetCachedPropertyValue(P_VALUE) or "")
                    value = str(value).strip().replace("\n", " ")
                except Exception:
                    value = ""
            out.append(Element(0, role, name[:80], (r.left, r.top, w, h), value[:60], pw, el, focused=focused))
        except Exception:
            continue
    return prioritize_elements(out, MAX_ELEMENTS)


def prioritize_elements(out: list[Element], limit: int = MAX_ELEMENTS) -> list[Element]:
    """按阅读顺序去重并分层截断：确保焦点控件与底部输入栏/主按钮不被顶部大量菜单项挤掉。"""
    ordered = sorted(out, key=lambda e: (e.rect[1] // 12, e.rect[0]))
    seen, uniq = set(), []
    for e in ordered:
        k = (e.role, e.name, e.center[0] // 6, e.center[1] // 6)
        if k in seen:
            continue
        seen.add(k)
        uniq.append(e)
    if len(uniq) > limit:
        tier1, tier2, tier3 = [], [], []
        for e in uniq:
            if e.focused or e.role in _TEXT_ROLES:
                tier1.append(e)
            elif e.role in ("button", "splitbutton", "tab", "link", "checkbox", "radio", "slider", "spinner"):
                tier2.append(e)
            else:
                tier3.append(e)
        picked = (tier1 + tier2 + tier3)[:limit]
        picked.sort(key=lambda e: (e.rect[1] // 12, e.rect[0]))
        uniq = picked
    for i, e in enumerate(uniq, 1):
        e.id = i
    return uniq


def elements(hwnd: int, clip: tuple[int, int, int, int] | None = None, timeout: float = 1.5) -> list[Element]:
    """前台窗口的可交互元素；超时（某些应用无障碍树巨大）就返回空，模型改用像素坐标。"""
    try:
        return _get().run(_elements_impl, hwnd, clip, timeout=timeout)
    except Exception:
        return []


# ---------------------------------------------------------------- 元素动作

def _check_fresh(el: Element) -> None:
    try:
        r = el.ref.CurrentBoundingRectangle
        name = (el.ref.CurrentName or "").strip().replace("\n", " ")[:80]
    except Exception:
        raise StaleTarget("元素已消失")
    if abs(r.left - el.rect[0]) > 6 or abs(r.top - el.rect[1]) > 6 or (name and name != el.name):
        raise StaleTarget("元素已变化")


def _pattern(el, pid: int, iface):
    try:
        p = el.GetCurrentPattern(pid)
        if p:
            return p.QueryInterface(iface)
    except Exception:
        pass
    return None


def _press_impl(el: Element) -> str:
    u = _get()
    U = u.U
    _check_fresh(el)
    ref = el.ref
    if el.role in _TEXT_ROLES:
        ref.SetFocus()
        return "focus"
    p = _pattern(ref, 10000, U.IUIAutomationInvokePattern)
    if p:
        p.Invoke()
        return "invoke"
    p = _pattern(ref, 10015, U.IUIAutomationTogglePattern)
    if p:
        p.Toggle()
        return "toggle"
    p = _pattern(ref, 10010, U.IUIAutomationSelectionItemPattern)
    if p:
        p.Select()
        return "select"
    p = _pattern(ref, 10005, U.IUIAutomationExpandCollapsePattern)
    if p:
        if p.CurrentExpandCollapseState == 0:
            p.Expand()
        else:
            p.Collapse()
        return "expand"
    p = _pattern(ref, 10018, U.IUIAutomationLegacyIAccessiblePattern)
    if p:
        try:
            p.DoDefaultAction()
            return "default"
        except Exception:
            pass
    return ""  # 没有可用模式：调用方退回到点击中心


def press(el: Element) -> str:
    return _get().run(_press_impl, el)


def _set_value_impl(el: Element, text: str) -> bool:
    U = _get().U
    _check_fresh(el)
    p = _pattern(el.ref, 10002, U.IUIAutomationValuePattern)
    if p and not p.CurrentIsReadOnly:
        p.SetValue(text)
        return True
    return False


def set_value(el: Element, text: str) -> bool:
    return _get().run(_set_value_impl, el, text)


def _focus_impl(el: Element) -> None:
    _check_fresh(el)
    el.ref.SetFocus()


def focus(el: Element) -> None:
    _get().run(_focus_impl, el)


# ---------------------------------------------------------------- 指定坐标处的元素（安全检查用）

def _at_impl(x: int, y: int) -> tuple[str, str]:
    u = _get()
    if not u.ok:
        return "", ""
    from ctypes import wintypes
    pt = wintypes.POINT(x, y)
    el = u.auto.ElementFromPoint(pt)
    if not el:
        return "", ""
    return ROLES.get(el.CurrentControlType, "other"), (el.CurrentName or "").strip()[:80]


def element_at(x: int, y: int) -> tuple[str, str]:
    try:
        return _get().run(_at_impl, x, y, timeout=0.6)
    except Exception:
        return "", ""


def _focused_impl() -> tuple[str, str, bool]:
    u = _get()
    if not u.ok:
        return "", "", False
    el = u.auto.GetFocusedElement()
    if not el:
        return "", "", False
    return ROLES.get(el.CurrentControlType, "other"), (el.CurrentName or "").strip()[:80], bool(el.CurrentIsPassword)


def focused() -> tuple[str, str, bool]:
    try:
        return _get().run(_focused_impl, timeout=0.6)
    except Exception:
        return "", "", False


if __name__ == "__main__":  # 调试：列出前台窗口元素
    from freefall_win.desktop import win32
    win32.enable_dpi_awareness()
    time.sleep(2)
    t0 = time.perf_counter()
    els = elements(win32.foreground_window())
    print(f"{len(els)} elements in {(time.perf_counter() - t0) * 1000:.0f} ms")
    for e in els[:40]:
        print(e.id, e.role, repr(e.name), e.rect, repr(e.value))
