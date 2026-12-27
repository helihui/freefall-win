"""执行器：SendInput 注入鼠标键盘 + 打开应用/文件夹/网址。

三种注入方式：
- dry-run：什么都不做，只返回“将会……”
- background：动作完成后把你的指针放回原处（元素命令走 UIA，指针根本不动）
- drive：真鼠标真键盘，像人一样操作
所有注入事件带 dwExtraInfo=TAG，钩子据此区分“是我们还是用户”。
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import threading
import time
import webbrowser
from ctypes import wintypes
from pathlib import Path

from freefall_win.desktop import keys as K
from freefall_win.desktop import win32

user32 = win32.user32
TAG = 0x46524545  # "FREE"

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE, KEYEVENTF_SCANCODE = 0x1, 0x2, 0x4, 0x8
MOUSEEVENTF_MOVE, MOUSEEVENTF_ABSOLUTE, MOUSEEVENTF_VIRTUALDESK = 0x1, 0x8000, 0x4000
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x0800, 0x01000
BUTTONS = {"left": (0x2, 0x4), "right": (0x8, 0x10), "middle": (0x20, 0x40)}


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _U(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT


def _send(events: list[INPUT]) -> None:
    if not events:
        return
    arr = (INPUT * len(events))(*events)
    user32.SendInput(len(events), arr, ctypes.sizeof(INPUT))


def _key(vk: int, up: bool, extended: bool = False) -> INPUT:
    scan = user32.MapVirtualKeyW(vk, 0)
    flags = (KEYEVENTF_KEYUP if up else 0) | (KEYEVENTF_EXTENDEDKEY if extended else 0)
    i = INPUT(type=INPUT_KEYBOARD)
    i.u.ki = KEYBDINPUT(vk, scan, flags, 0, TAG)
    return i


def _uni(code: int, up: bool) -> INPUT:
    i = INPUT(type=INPUT_KEYBOARD)
    i.u.ki = KEYBDINPUT(0, code, KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if up else 0), 0, TAG)
    return i


def _mouse(flags: int, data: int = 0, dx: int = 0, dy: int = 0) -> INPUT:
    i = INPUT(type=INPUT_MOUSE)
    i.u.mi = MOUSEINPUT(dx, dy, ctypes.c_uint32(data).value, flags, 0, TAG)
    return i


def _abs_move(x: int, y: int) -> INPUT:
    vl, vt, vw, vh = win32.virtual_screen()
    nx = int((x - vl) * 65535 / max(1, vw - 1))
    ny = int((y - vt) * 65535 / max(1, vh - 1))
    return _mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, 0, nx, ny)


class Executor:
    def __init__(self, mode: str = "drive", stop: threading.Event | None = None):
        self.mode = mode  # dry-run | background | drive | guide
        self.stop = stop or threading.Event()
        self.held_keys: list[str] = []
        self.held_mouse: str | None = None
        self.last_injected = 0.0  # 注入时刻，钩子用来忽略我们自己的事件余波

    # ------------------------------------------------ 基础
    @property
    def dry(self) -> bool:
        return self.mode in ("dry-run", "guide")

    def _mark(self):
        self.last_injected = time.monotonic()

    def _inject(self, events: list) -> None:
        self._mark()  # 先标记：钩子可能在注入调用返回前就看到事件
        _send(events)
        self._mark()

    def _goto(self, x: int, y: int) -> None:
        self._mark()
        user32.SetCursorPos(int(x), int(y))
        self._inject([_abs_move(x, y)])  # 一个真实的移动事件，触发悬停
        self._mark()

    def _restore_after(self):
        """background 模式：动作后把用户指针放回去。"""
        return _Restore(self.mode == "background")

    # ------------------------------------------------ 鼠标
    def move(self, x: int, y: int) -> str:
        if self.dry:
            return f"将移动到 {x},{y}"
        self._goto(x, y)
        return "ok"

    def click(self, x: int, y: int, button: str = "left", count: int = 1) -> str:
        if self.dry:
            return f"将点击 {x},{y}"
        down, up = BUTTONS[button]
        with self._restore_after():
            self._goto(x, y)
            time.sleep(0.006)
            for _ in range(count):
                self._inject([_mouse(down)])
                time.sleep(0.004)
                self._inject([_mouse(up)])
                if count > 1:
                    time.sleep(0.012)
            time.sleep(0.012)
        return "ok"

    def drag(self, x1: int, y1: int, x2: int, y2: int, button: str = "left") -> str:
        if self.dry:
            return f"将拖拽 {x1},{y1} -> {x2},{y2}"
        down, up = BUTTONS[button]
        with self._restore_after():
            self._goto(x1, y1)
            time.sleep(0.04)
            self._inject([_mouse(down)])
            steps = 14
            for i in range(1, steps + 1):
                if self.stop.is_set():
                    break
                t = i / steps
                t = t * t * (3 - 2 * t)
                self._inject([_abs_move(round(x1 + (x2 - x1) * t), round(y1 + (y2 - y1) * t))])
                time.sleep(0.012)
            time.sleep(0.05)
            self._inject([_mouse(up)])
            self._mark()
        return "ok"

    def scroll(self, x: int, y: int, dx: float, dy: float) -> str:
        if self.dry:
            return f"将在 {x},{y} 滚动 {dx:.0f},{dy:.0f}"
        with self._restore_after():
            self._goto(x, y)
            time.sleep(0.02)
            ny = round(dy / 100)  # 约 100 截图像素 = 一格（3 行）
            nx = round(dx / 100)
            if dy and not ny:
                ny = 1 if dy > 0 else -1
            if dx and not nx:
                nx = 1 if dx > 0 else -1
            evs = [_mouse(MOUSEEVENTF_WHEEL, -120 if ny > 0 else 120) for _ in range(abs(ny))]
            evs += [_mouse(MOUSEEVENTF_HWHEEL, 120 if nx > 0 else -120) for _ in range(abs(nx))]
            for e in evs:  # 分开发送，让应用逐格处理（平滑滚动更稳）
                self._inject([e])
                time.sleep(0.008)
            self._mark()
        return "ok"

    def mouse_hold(self, button: str = "left") -> str:
        if self.dry:
            return "将按住鼠标"
        self._inject([_mouse(BUTTONS[button][0])])
        self.held_mouse = button
        self._mark()
        return "ok"

    def mouse_release(self) -> str:
        if self.dry or not self.held_mouse:
            return "ok"
        self._inject([_mouse(BUTTONS[self.held_mouse][1])])
        self.held_mouse = None
        self._mark()
        return "ok"

    # ------------------------------------------------ 键盘
    def type_text(self, text: str, *, allow_paste: bool = True) -> str:
        if self.dry:
            return f"将输入 {len(text)} 个字符"
        # 中文或较长文本优先走剪贴板粘贴（更快、不丢字、兼容微信/Electron/ChatGPT/浏览器）
        if allow_paste and (len(text) > 10 or any(ord(c) > 127 for c in text)):
            old = win32.clipboard_get()
            if win32.clipboard_set(text):
                time.sleep(0.01)
                self.press(["ctrl", "v"])
                time.sleep(0.04)
                # 后台异步延迟还原旧剪贴板，既给 Electron 充足读取时间又实现主流程 0 阻塞
                if old and old != text:
                    def _restore_clip(prev=old, cur=text):
                        time.sleep(0.35)
                        if win32.clipboard_get() == cur:
                            win32.clipboard_set(prev)
                    threading.Thread(target=_restore_clip, daemon=True).start()
                return "ok"
        chunk: list[INPUT] = []
        for ch in text.replace("\r\n", "\n"):
            if self.stop.is_set():
                return "stopped"
            if ch == "\n":
                chunk += [_key(0x0D, False), _key(0x0D, True)]
            elif ch == "\t":
                chunk += [_key(0x09, False), _key(0x09, True)]
            else:
                b = ch.encode("utf-16-le")
                for k in range(0, len(b), 2):
                    code = b[k] | (b[k + 1] << 8)
                    chunk += [_uni(code, False), _uni(code, True)]
            if len(chunk) >= 64:
                self._inject(chunk)
                chunk = []
                time.sleep(0.004)
        self._inject(chunk)
        self._mark()
        return "ok"

    def press(self, combo: list[str]) -> str:
        if self.dry:
            return f"将按下 {'+'.join(combo)}"
        mods = [k for k in combo if k in K.MODIFIERS and k not in self.held_keys]
        main = [k for k in combo if k not in K.MODIFIERS]
        # 组合键分步发送：Electron/Chromium 常忽略同一微秒内的 Ctrl+V/Ctrl+A
        if mods and main:
            for m in mods:
                self._inject([_key(K.VK[m], False, m in K.EXTENDED)])
            time.sleep(0.006)
            for k in main:
                self._inject([_key(K.VK[k], False, k in K.EXTENDED)])
                time.sleep(0.005)
                self._inject([_key(K.VK[k], True, k in K.EXTENDED)])
            time.sleep(0.006)
            for m in reversed(mods):
                self._inject([_key(K.VK[m], True, m in K.EXTENDED)])
            return "ok"
        evs = [_key(K.VK[m], False, m in K.EXTENDED) for m in mods]
        for k in main:
            evs += [_key(K.VK[k], False, k in K.EXTENDED), _key(K.VK[k], True, k in K.EXTENDED)]
        evs += [_key(K.VK[m], True, m in K.EXTENDED) for m in reversed(mods)]
        self._inject(evs)
        return "ok"

    def hold(self, key: str) -> str:
        if self.dry:
            return f"将按住 {key}"
        if key not in self.held_keys:
            self._inject([_key(K.VK[key], False, key in K.EXTENDED)])
            self.held_keys.append(key)
            self._mark()
        return "ok"

    def release(self, key: str) -> str:
        if self.dry:
            return "ok"
        targets = list(self.held_keys) if key == "all" else [key]
        for k in reversed(targets):
            self._inject([_key(K.VK[k], True, k in K.EXTENDED)])
            if k in self.held_keys:
                self.held_keys.remove(k)
        if key == "all":
            self.mouse_release()
        self._mark()
        return "ok"

    def release_everything(self) -> None:
        """急停：松开所有按住的键和鼠标。"""
        try:
            for k in reversed(self.held_keys):
                self._inject([_key(K.VK[k], True, k in K.EXTENDED)])
            self.held_keys.clear()
            if self.held_mouse:
                self._inject([_mouse(BUTTONS[self.held_mouse][1])])
                self.held_mouse = None
        except Exception:
            pass

    # ------------------------------------------------ 打开
    def open(self, target: str) -> str:
        how, arg = resolve_open(target)
        if how == "none":
            return f"error: 找不到「{target}」"
        if self.dry:
            return f"将打开 {arg}"
        if how == "window":
            win32.focus_window_by_name(arg)
        elif how == "url":
            webbrowser.open(arg)
        elif how == "path":
            os.startfile(arg)
        elif how == "app":
            subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{arg}"], creationflags=0x08000000)
        elif how == "exe":
            subprocess.Popen(arg, shell=True, creationflags=0x08000000)
        elif how == "search":  # 兜底：开始菜单搜索
            self.press(["win"])
            time.sleep(0.45)
            self.type_text(arg, allow_paste=False)
            time.sleep(0.7)
            self.press(["enter"])
        self._mark()
        return "ok"

    def focus_window(self, target: str) -> str:
        if self.dry:
            return f"将切换到窗口「{target}」"
        hit = win32.focus_window_by_name(target)
        if not hit:
            return f"error: 找不到标题或进程含「{target}」的窗口"
        self._mark()
        time.sleep(0.025)
        return "ok"


class _Restore:
    def __init__(self, active: bool):
        self.active = active
        self.pos = None

    def __enter__(self):
        if self.active:
            self.pos = win32.cursor_pos()
        return self

    def __exit__(self, *exc):
        if self.active and self.pos:
            time.sleep(0.03)
            user32.SetCursorPos(*self.pos)
        return False


# ---------------------------------------------------------------- open 解析

_FOLDERS = {
    "downloads": "Downloads", "下载": "Downloads", "download": "Downloads",
    "documents": "Documents", "文档": "Documents", "我的文档": "Documents",
    "desktop": "Desktop", "桌面": "Desktop", "pictures": "Pictures", "图片": "Pictures", "照片": "Pictures",
    "music": "Music", "音乐": "Music", "videos": "Videos", "视频": "Videos", "home": "", "主目录": "",
}
_EXES = {
    "notepad": "notepad", "记事本": "notepad", "calculator": "calc", "计算器": "calc", "calc": "calc",
    "paint": "mspaint", "画图": "mspaint", "cmd": "start cmd", "命令提示符": "start cmd",
    "powershell": "start powershell", "terminal": "start wt", "终端": "start wt",
    "explorer": "explorer", "file explorer": "explorer", "文件资源管理器": "explorer", "资源管理器": "explorer",
    "此电脑": "explorer shell:MyComputerFolder", "this pc": "explorer shell:MyComputerFolder",
    "settings": "start ms-settings:", "设置": "start ms-settings:", "control panel": "control", "控制面板": "control",
    "task manager": "taskmgr", "任务管理器": "taskmgr", "回收站": "explorer shell:RecycleBinFolder",
    "recycle bin": "explorer shell:RecycleBinFolder",
}
_SITES = {
    "百度": "https://www.baidu.com", "baidu": "https://www.baidu.com", "google": "https://www.google.com",
    "谷歌": "https://www.google.com", "youtube": "https://www.youtube.com", "bilibili": "https://www.bilibili.com",
    "b站": "https://www.bilibili.com", "哔哩哔哩": "https://www.bilibili.com", "github": "https://github.com",
    "知乎": "https://www.zhihu.com", "淘宝": "https://www.taobao.com", "京东": "https://www.jd.com",
    "微博": "https://weibo.com", "gmail": "https://mail.google.com", "chatgpt": "https://chatgpt.com",
}

_apps_cache: list[tuple[str, str]] | None = None
_apps_lock = threading.Lock()


def _cache_file() -> Path:
    from freefall_win.core.config import data_dir
    return data_dir() / "start_apps.json"


def start_apps(refresh: bool = False) -> list[tuple[str, str]]:
    """开始菜单里所有应用 (名称, AppID)，缓存到磁盘，首次约 1 秒。"""
    global _apps_cache
    with _apps_lock:
        if _apps_cache is not None and not refresh:
            return _apps_cache
        f = _cache_file()
        if f.exists() and not refresh and time.time() - f.stat().st_mtime < 86400:
            try:
                _apps_cache = [tuple(x) for x in json.loads(f.read_text("utf-8"))]
                return _apps_cache
            except Exception:
                pass
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress"],
                capture_output=True, timeout=15, creationflags=0x08000000)
            data = json.loads(out.stdout.decode("utf-8", "ignore") or "[]")
            if isinstance(data, dict):
                data = [data]
            _apps_cache = [(d["Name"], d["AppID"]) for d in data if d.get("Name") and d.get("AppID")]
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(_apps_cache, ensure_ascii=False), "utf-8")
        except Exception:
            _apps_cache = []
        return _apps_cache


def installed_apps(refresh: bool = False) -> list[tuple[str, str]]:
    return start_apps(refresh=refresh)


def _norm(s: str) -> str:
    return re.sub(r"[\s\-_.]+", "", s.lower())


def _match_local_app(target: str, apps: list[tuple[str, str]], *, exact_only: bool = False) -> str | None:
    """在已安装的本地应用中匹配最佳 AppID：
    - 优先真正的本地桌面 App，降权 Chrome/Edge PWA 网页快捷方式（_crx_）和安装器/皮肤等附属工具
    - 同时匹配应用名与 AppID（如 'Codex' -> OpenAI.Codex_...!App）"""
    n = _norm(target)
    if not n:
        return None
    best: tuple[int, str] | None = None
    for name, appid in apps:
        nn = _norm(name)
        aid_low = appid.lower()
        is_pwa = "_crx_" in aid_low or aid_low.startswith(("chrome.", "msedge."))
        is_aux = any(w in name.lower() or w in aid_low for w in ("安装器", "setup", "uninstall", "skin", "proxy"))
        score = 0
        if nn == n:
            score = 100
        elif re.search(rf"(?:^|[._\-]){re.escape(n)}(?:[._\-!]|$)", aid_low):
            # AppID 精确段命中，例如 OpenAI.Codex_2p2nqsd0c76g0!App 命中 codex
            score = 92
        elif not exact_only and nn.startswith(n):
            score = 75
        elif not exact_only and n in nn:
            score = 60
        else:
            continue
        if is_pwa:
            score -= 50
        if is_aux:
            score -= 35
        if best is None or score > best[0]:
            best = (score, appid)
    return best[1] if (best and best[0] > 0) else None


def resolve_open(target: str) -> tuple[str, str]:
    """严格优先级：显式URL -> 显式网页请求 -> 本地路径/文件夹 -> 系统程序 -> 已打开桌面窗口 -> 本地已安装桌面App -> 内置网站 -> 开始菜单。"""
    t = target.strip().strip('"').strip()
    if not t:
        return "none", ""
    low = t.lower()
    # 1. 明确的网址
    if re.match(r"^(https?://|www\.)", low) or (
        re.match(r"^[\w-]+(\.[\w-]+)+(/\S*)?$", low) and " " not in low and "." in low and not os.path.exists(t)
    ):
        return "url", t if low.startswith("http") else "https://" + t
    # 2. 用户明确要求网页版（如 "chatgpt 网页版"）
    want_web = bool(re.search(r"(网页版?|网站|官网|\bweb\b)", low))
    clean_name = re.sub(r"(本地的?|桌面版?|客户端|网页版?|网站|官网|\bweb\b|\bdesktop\b|\blocal\b)", "", low).strip() or low
    if want_web and clean_name in _SITES:
        return "url", _SITES[clean_name]
    # 3. 本地路径 / 系统文件夹
    p = os.path.expandvars(os.path.expanduser(t))
    if os.path.exists(p):
        return "path", p
    key = re.sub(r"(文件夹|目录|folder)$", "", clean_name).strip()
    if key in _FOLDERS:
        return "path", str(Path.home() / _FOLDERS[key])
    # 4. 常用系统程序
    if clean_name in _EXES:
        return "exe", _EXES[clean_name]
    # 5. 已安装本地桌面 App（原生优先于 Chrome PWA 和网页 _SITES；若名字在内置网站表里，需精确命中本地 App 才优先）
    appid = _match_local_app(clean_name, start_apps(), exact_only=clean_name in _SITES)
    if appid:
        return "app", appid
    # 6. 本地没有对应桌面 App 时，再匹配内置常见网站
    if clean_name in _SITES:
        return "url", _SITES[clean_name]
    return "search", clean_name
