"""全局低级钩子（独立线程 + 消息循环）：
- 按住说话热键（默认 Ctrl+Win，Win 键被吞掉，不会弹开始菜单）
- 输入框热键（默认 Ctrl+Shift+Space）
- Esc 连按两次（1 秒内）急停
- 用户真实操作检测（区分我们注入的事件），用于“你一动就交还控制”
"""
from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes
from typing import Callable

from .executor import TAG

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WH_KEYBOARD_LL, WH_MOUSE_LL = 13, 14
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x100, 0x101, 0x104, 0x105
WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN, WM_MOUSEWHEEL = 0x200, 0x201, 0x204, 0x207, 0x20A
WM_QUIT = 0x12

LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
user32.CallNextHookEx.restype = LRESULT
user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE


class KBD(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class MSLL(ctypes.Structure):
    _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


# 修饰键组：任一 VK 按下即视为该修饰键按下
GROUPS = {
    "ctrl": {0x11, 0xA2, 0xA3}, "shift": {0x10, 0xA0, 0xA1}, "alt": {0x12, 0xA4, 0xA5}, "win": {0x5B, 0x5C},
    "space": {0x20}, "rctrl": {0xA3}, "ralt": {0xA5}, "capslock": {0x14},
}
for _i in range(1, 13):
    GROUPS[f"f{_i}"] = {0x6F + _i}
_MODS = GROUPS["ctrl"] | GROUPS["shift"] | GROUPS["alt"] | GROUPS["win"]


def parse_hotkey(spec: str) -> list[set[int]]:
    out = []
    for part in spec.lower().replace(" ", "").split("+"):
        if part in GROUPS:
            out.append(GROUPS[part])
        elif len(part) == 1 and part.isalnum():
            out.append({ord(part.upper())})
    return out


class Hooks:
    def __init__(self, ptt: str = "ctrl+win", bar: str = "ctrl+shift+space",
                 on_ptt_down: Callable[[], None] = lambda: None, on_ptt_up: Callable[[], None] = lambda: None,
                 on_bar: Callable[[], None] = lambda: None, on_kill: Callable[[], None] = lambda: None,
                 on_user_input: Callable[[], None] = lambda: None, on_escape: Callable[[], None] = lambda: None):
        self.set_hotkeys(ptt, bar)
        self.on_ptt_down, self.on_ptt_up, self.on_bar = on_ptt_down, on_ptt_up, on_bar
        self.on_kill, self.on_user_input, self.on_escape = on_kill, on_user_input, on_escape
        self.down: set[int] = set()
        self.ptt_active = False
        self.swallowed: set[int] = set()
        self.last_esc = 0.0
        self.last_pt: tuple[int, int] | None = None
        self.move_acc = 0.0
        self._thread: threading.Thread | None = None
        self._tid = 0
        self.ok = False

    def set_hotkeys(self, ptt: str, bar: str) -> None:
        self.ptt = parse_hotkey(ptt)
        self.bar = parse_hotkey(bar)
        self.ptt_vks = set().union(*self.ptt) if self.ptt else set()

    # ------------------------------------------------------------
    def _all_down(self, combo: list[set[int]], extra: int | None = None) -> bool:
        d = self.down | ({extra} if extra is not None else set())
        return bool(combo) and all(g & d for g in combo)

    def _kbd(self, n, wp, lp):
        if n == 0:
            k = ctypes.cast(lp, ctypes.POINTER(KBD)).contents
            vk = k.vkCode
            injected = bool(k.flags & 0x10) or k.dwExtraInfo == TAG
            is_down = wp in (WM_KEYDOWN, WM_SYSKEYDOWN)
            if not injected:
                try:
                    r = self._key(vk, is_down)
                except Exception:
                    r = False
                if r:
                    return 1
        return user32.CallNextHookEx(None, n, wp, lp)

    def _key(self, vk: int, is_down: bool) -> bool:
        """返回 True = 吞掉这个事件。"""
        swallow = False
        if is_down:
            first = vk not in self.down
            # 输入框热键
            if first and self.bar and self._all_down(self.bar, vk) and vk in self.bar[-1]:
                self.down.add(vk)
                self.swallowed.add(vk)
                self.on_bar()
                return True
            # Win 作为说话热键的一部分时吞掉，避免开始菜单
            if vk in GROUPS["win"] and any(g == GROUPS["win"] for g in self.ptt) and (self.down - GROUPS["win"]) & self.ptt_vks:
                swallow = True
                self.swallowed.add(vk)
            self.down.add(vk)
            if not self.ptt_active and self._all_down(self.ptt):
                self.ptt_active = True
                self.on_ptt_down()
            elif first:
                if vk == 0x1B:
                    now = time.monotonic()
                    if now - self.last_esc < 1.0:
                        self.last_esc = 0.0
                        self.on_kill()
                    else:
                        self.last_esc = now
                        self.on_escape()
                elif vk not in self.ptt_vks and vk not in _MODS and not self.ptt_active:
                    self.on_user_input()
        else:
            self.down.discard(vk)
            if vk in self.swallowed:
                self.swallowed.discard(vk)
                swallow = True
            if self.ptt_active and not self._all_down(self.ptt):
                self.ptt_active = False
                self.on_ptt_up()
        return swallow

    def _mouse(self, n, wp, lp):
        if n == 0:
            m = ctypes.cast(lp, ctypes.POINTER(MSLL)).contents
            injected = bool(m.flags & 0x1) or m.dwExtraInfo == TAG
            try:
                if not injected:
                    if wp in (WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN, WM_MOUSEWHEEL):
                        self.on_user_input()
                    elif wp == WM_MOUSEMOVE:
                        p = (m.pt.x, m.pt.y)
                        if self.last_pt is not None:
                            self.move_acc += abs(p[0] - self.last_pt[0]) + abs(p[1] - self.last_pt[1])
                            if self.move_acc > 40:
                                self.move_acc = 0
                                self.on_user_input()
                        self.last_pt = p
                else:
                    self.last_pt = (m.pt.x, m.pt.y)
                    self.move_acc = 0
            except Exception:
                pass
        return user32.CallNextHookEx(None, n, wp, lp)

    # ------------------------------------------------------------
    def start(self) -> None:
        ready = threading.Event()

        def loop():
            self._tid = kernel32.GetCurrentThreadId()
            self._kp = HOOKPROC(self._kbd)
            self._mp = HOOKPROC(self._mouse)
            hmod = kernel32.GetModuleHandleW(None)
            hk = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kp, hmod, 0)
            hm = user32.SetWindowsHookExW(WH_MOUSE_LL, self._mp, hmod, 0)
            self.ok = bool(hk)
            ready.set()
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            if hk:
                user32.UnhookWindowsHookEx(hk)
            if hm:
                user32.UnhookWindowsHookEx(hm)

        self._thread = threading.Thread(target=loop, daemon=True, name="hooks")
        self._thread.start()
        ready.wait(3)

    def stop(self) -> None:
        if self._tid:
            user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
