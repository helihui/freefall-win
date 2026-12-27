"""Win32 小工具：DPI、显示器、前台窗口、截屏排除。全部用 ctypes，零依赖。

坐标约定：本项目所有“屏幕坐标”都是虚拟桌面的物理像素（进程是 Per-Monitor V2 DPI 感知）。
"""
from __future__ import annotations

import ctypes
import os
from ctypes import wintypes
from dataclasses import dataclass

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


def enable_dpi_awareness() -> None:
    """尽早调用：让所有坐标都是物理像素。"""
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            user32.SetProcessDPIAware()


class RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG), ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


@dataclass(frozen=True)
class Monitor:
    index: int
    name: str  # \\.\DISPLAY1，与 QScreen.name() 一致
    left: int
    top: int
    width: int
    height: int
    primary: bool

    def contains(self, x: int, y: int) -> bool:
        return self.left <= x < self.left + self.width and self.top <= y < self.top + self.height


MonitorEnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(RECT), wintypes.LPARAM)


def monitors() -> list[Monitor]:
    out: list[Monitor] = []

    def cb(hmon, hdc, rect, lparam):
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(MONITORINFOEXW)
        user32.GetMonitorInfoW(hmon, ctypes.byref(info))
        r = info.rcMonitor
        out.append(Monitor(len(out), info.szDevice, r.left, r.top, r.right - r.left, r.bottom - r.top, bool(info.dwFlags & 1)))
        return True

    user32.EnumDisplayMonitors(None, None, MonitorEnumProc(cb), 0)
    return out


def virtual_screen() -> tuple[int, int, int, int]:
    return (user32.GetSystemMetrics(76), user32.GetSystemMetrics(77), user32.GetSystemMetrics(78), user32.GetSystemMetrics(79))


def cursor_pos() -> tuple[int, int]:
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def foreground_window() -> int:
    return user32.GetForegroundWindow() or 0


def window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    r = RECT()
    if not hwnd or not user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return None
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def window_title(hwnd: int) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def window_pid(hwnd: int) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def process_name(pid: int) -> str:
    h = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(520)
        size = wintypes.DWORD(520)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
        return ""
    finally:
        kernel32.CloseHandle(h)


EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def running_apps() -> list[tuple[str, str, str]]:
    """返回可见顶层窗口的 (进程名, 窗口标题, 可执行文件路径)。"""
    out = []

    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or not window_title(hwnd).strip():
            return True
        pid = window_pid(hwnd)
        if pid == os.getpid():
            return True
        name = process_name(pid)
        path = ""
        h = kernel32.OpenProcess(0x1000, False, pid)
        if h:
            try:
                buf = ctypes.create_unicode_buffer(520)
                size = wintypes.DWORD(520)
                if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                    path = buf.value
            finally:
                kernel32.CloseHandle(h)
        out.append((name, window_title(hwnd), path))
        return True

    user32.EnumWindows(EnumWindowsProc(cb), 0)
    return out


def active_app() -> tuple[str, str]:
    """(进程名, 窗口标题)，忽略自己的窗口。"""
    hwnd = foreground_window()
    if not hwnd:
        return "", ""
    pid = window_pid(hwnd)
    if pid == os.getpid():
        return "Freefall", ""
    return process_name(pid), window_title(hwnd)


def monitor_for_point(x: int, y: int) -> Monitor:
    mons = monitors()
    for m in mons:
        if m.contains(x, y):
            return m
    return next((m for m in mons if m.primary), mons[0])


def monitor_for_hwnd(hwnd: int) -> Monitor:
    r = window_rect(hwnd)
    if r and r[2] > 20 and r[3] > 20:
        return monitor_for_point(r[0] + r[2] // 2, r[1] + r[3] // 2)
    return monitor_for_point(*cursor_pos())


def monitor_label(mon: Monitor, mons: list[Monitor] | None = None) -> str:
    if mon.primary:
        return "主屏"
    all_m = mons if mons is not None else monitors()
    exts = [m for m in all_m if not m.primary]
    if len(exts) <= 1:
        return "扩展屏"
    for i, m in enumerate(exts, 1):
        if m.index == mon.index:
            return f"扩展屏{i}"
    return "扩展屏"


def monitor_summary(current: Monitor | None = None) -> str:
    mons = monitors()
    if len(mons) <= 1:
        return ""
    cur_idx = current.index if current else -1
    parts = []
    for m in mons:
        tag = "*" if m.index == cur_idx else ""
        parts.append(f"{tag}[{monitor_label(m, mons)}] {m.width}x{m.height} @({m.left},{m.top})")
    return " | ".join(parts)


def find_monitor(query: str) -> Monitor | None:
    mons = monitors()
    if not mons:
        return None
    q = (query or "").strip().lower()
    if any(k in q for k in ("主", "primary", "main", "1")):
        return next((m for m in mons if m.primary), mons[0])
    if any(k in q for k in ("扩展", "副", "ext", "second", "2")):
        exts = [m for m in mons if not m.primary]
        if exts:
            for i, m in enumerate(exts, 1):
                if str(i) in q and i > 1:
                    return m
            return exts[0]
    for m in mons:
        if q in monitor_label(m, mons).lower() or q in m.name.lower():
            return m
    return None


def working_monitor() -> Monitor:
    """要“看”的显示器：前台窗口所在的显示器，否则光标所在的显示器。"""
    hwnd = foreground_window()
    if hwnd and window_pid(hwnd) != os.getpid():
        r = window_rect(hwnd)
        if r and r[2] > 50 and r[3] > 50:
            return monitor_for_point(r[0] + r[2] // 2, r[1] + r[3] // 2)
    return monitor_for_point(*cursor_pos())


def exclude_from_capture(hwnd: int) -> bool:
    """WDA_EXCLUDEFROMCAPTURE：我们的覆盖层不会出现在发给模型的截图里（Win10 2004+）。"""
    try:
        return bool(user32.SetWindowDisplayAffinity(wintypes.HWND(hwnd), 0x11))
    except Exception:
        return False


def set_no_activate(hwnd: int) -> None:
    """WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW：点击不抢焦点、不出现在任务栏。"""
    GWL_EXSTYLE = -20
    style = user32.GetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE)
    user32.SetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE, style | 0x08000000 | 0x00000080)


def set_click_through(hwnd: int) -> None:
    """WS_EX_LAYERED | WS_EX_TRANSPARENT | NOACTIVATE | TOOLWINDOW：鼠标穿透。"""
    GWL_EXSTYLE = -20
    style = user32.GetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE)
    user32.SetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE, style | 0x00080000 | 0x00000020 | 0x08000000 | 0x00000080)


def bring_to_front(hwnd: int) -> bool:
    """尽量绕过 Windows 前台锁，将目标窗口真正置前并返回是否成功。"""
    if not hwnd or not user32.IsWindow(hwnd):
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    else:
        user32.ShowWindow(hwnd, 5)  # SW_SHOW
    fg = user32.GetForegroundWindow()
    if fg == hwnd:
        return True
    cur_tid = kernel32.GetCurrentThreadId()
    fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    tgt_tid = user32.GetWindowThreadProcessId(hwnd, None)
    attached_fg = False
    attached_tgt = False
    try:
        if fg_tid and fg_tid != cur_tid:
            attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        if tgt_tid and tgt_tid != cur_tid:
            attached_tgt = bool(user32.AttachThreadInput(cur_tid, tgt_tid, True))
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        if user32.GetForegroundWindow() != hwnd:
            # Windows 允许持有 Alt 按键状态的进程切换前台
            user32.keybd_event(0x12, 0, 0, 0)
            user32.SetForegroundWindow(hwnd)
            user32.keybd_event(0x12, 0, 2, 0)
    finally:
        if attached_tgt:
            user32.AttachThreadInput(cur_tid, tgt_tid, False)
        if attached_fg:
            user32.AttachThreadInput(cur_tid, fg_tid, False)
    return user32.GetForegroundWindow() == hwnd


def list_windows(limit: int = 20) -> list[tuple[int, str, str]]:
    """列出当前可见的顶层应用窗口：[(hwnd, process_name, title), ...]。"""
    return [(h, p, t) for h, p, t, _r in list_windows_with_rects(limit)]


def list_windows_with_rects(limit: int = 30) -> list[tuple[int, str, str, tuple[int, int, int, int]]]:
    """列出当前可见顶层应用窗口及其物理矩形：[(hwnd, proc, title, (l,t,w,h)), ...]。"""
    out: list[tuple[int, str, str, tuple[int, int, int, int]]] = []
    mypid = os.getpid()
    EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _):
        if len(out) >= limit:
            return False
        if not user32.IsWindowVisible(hwnd):
            return True
        if user32.GetWindowLongW(hwnd, -20) & 0x00000080:  # WS_EX_TOOLWINDOW
            return True
        title = window_title(hwnd).strip()
        if not title or title in ("Program Manager", "Windows Input Experience"):
            return True
        pid = window_pid(hwnd)
        if pid == mypid:
            return True
        r = window_rect(hwnd)
        if not r or (r[2] < 80 and r[3] < 80 and not user32.IsIconic(hwnd)):
            return True
        out.append((hwnd, process_name(pid), title[:80], r))
        return True

    user32.EnumWindows(EnumProc(cb), 0)
    return out


def privacy_rects(patterns: list[str]) -> list[tuple[int, int, int, int]]:
    """找出所有命中隐私黑名单且未最小化的可见窗口矩形。"""
    pats = [p.strip().lower() for p in patterns if p.strip()]
    if not pats:
        return []
    rects = []
    for hwnd, proc, title, r in list_windows_with_rects(40):
        if user32.IsIconic(hwnd):
            continue
        hay = f"{proc} {title}".lower()
        if any(p in hay for p in pats):
            rects.append(r)
    return rects


def is_privacy_window(hwnd: int, patterns: list[str]) -> bool:
    pats = [p.strip().lower() for p in patterns if p.strip()]
    if not pats or not hwnd:
        return False
    hay = f"{process_name(window_pid(hwnd))} {window_title(hwnd)}".lower()
    return any(p in hay for p in pats)


def is_private_allowed(hwnd: int, allow_pattern: str) -> bool:
    """单应用 Private 白名单：非空时仅允许命中白名单的应用（或 Freefall 自身）。"""
    pat = (allow_pattern or "").strip().lower()
    if not pat or not hwnd:
        return True
    pid = window_pid(hwnd)
    if pid == os.getpid():
        return True
    hay = f"{process_name(pid)} {window_title(hwnd)}".lower()
    return pat in hay


def non_private_rects(allow_pattern: str) -> list[tuple[int, int, int, int]]:
    """找出所有未命中单应用白名单的可见窗口矩形，用于在 Private 模式下整窗遮罩涂黑。"""
    pat = (allow_pattern or "").strip().lower()
    if not pat:
        return []
    rects = []
    for hwnd, proc, title, r in list_windows_with_rects(40):
        if user32.IsIconic(hwnd):
            continue
        hay = f"{proc} {title}".lower()
        if pat not in hay:
            rects.append(r)
    return rects


def set_autostart(enabled: bool, command: str = "") -> bool:
    """设置/取消 Windows 开机自启（写入当前用户 Run 注册表，无需管理员权限）。"""
    try:
        import winreg
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as k:
            if enabled and command:
                winreg.SetValueEx(k, "FreefallWin", 0, winreg.REG_SZ, command)
            else:
                try:
                    winreg.DeleteValue(k, "FreefallWin")
                except FileNotFoundError:
                    pass
        return True
    except Exception:
        return False


def get_autostart() -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_READ) as k:
            winreg.QueryValueEx(k, "FreefallWin")
            return True
    except Exception:
        return False


_APP_ALIASES = {
    "微信": ("wechat", "weixin"),
    "企业微信": ("wxwork",),
    "钉钉": ("dingtalk",),
    "飞书": ("feishu", "lark"),
    "记事本": ("notepad",),
    "计算器": ("calc", "calculator"),
    "浏览器": ("chrome", "msedge", "edge", "firefox"),
    "谷歌浏览器": ("chrome",),
    "终端": ("windowsterminal", "wt", "cmd", "powershell"),
    "资源管理器": ("explorer",),
    "设置": ("systemsettings", "settings"),
    "画图": ("mspaint",),
}


def focus_window_by_name(query: str) -> str | None:
    """按窗口标题、进程名或常见中文别名模糊切换窗口，返回命中的窗口标题。"""
    q = query.strip().lower()
    if not q:
        return None
    candidates = [q, *_APP_ALIASES.get(q, ())]
    wins = list_windows(40)
    for cand in candidates:
        for hwnd, proc, title in wins:
            p_low = proc.lower()
            if cand == title.lower() or cand == p_low or cand == p_low.removesuffix(".exe"):
                bring_to_front(hwnd)
                return title
    for cand in candidates:
        for hwnd, proc, title in wins:
            if cand in title.lower() or cand in proc.lower():
                bring_to_front(hwnd)
                return title
    return None


def clipboard_get() -> str:
    try:
        import win32clipboard
        win32clipboard.OpenClipboard()
        try:
            if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_UNICODETEXT):
                return win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT) or ""
        finally:
            win32clipboard.CloseClipboard()
    except Exception:
        pass
    return ""


def clipboard_set(text: str) -> bool:
    try:
        import win32clipboard
        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32clipboard.CF_UNICODETEXT, text)
            return True
        finally:
            win32clipboard.CloseClipboard()
    except Exception:
        return False


def window_from_point(x: int, y: int) -> tuple[int, str, str] | None:
    """获取屏幕坐标 (x, y) 所在的最顶层可见应用窗口 (hwnd, proc_name, title)。"""
    pt = ctypes.wintypes.POINT(int(x), int(y))
    hwnd = user32.WindowFromPoint(pt)
    if not hwnd:
        return None
    root = user32.GetAncestor(hwnd, 2) or hwnd  # GA_ROOT = 2
    if not user32.IsWindow(root):
        return None
    pid = window_pid(root)
    proc = _proc_name(pid) if pid else ""
    n = user32.GetWindowTextLengthW(root)
    title = ""
    if n > 0:
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(root, buf, n + 1)
        title = buf.value.strip()
    return int(root), proc, title
