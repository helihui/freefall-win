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


def bring_to_front(hwnd: int) -> None:
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    user32.SetForegroundWindow(hwnd)
