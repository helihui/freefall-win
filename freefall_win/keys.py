"""按键名 -> Windows 虚拟键码。模型常写 mac 的 cmd/option，这里统一映射到 ctrl/alt。"""
from __future__ import annotations

MODIFIERS = {"ctrl", "shift", "alt", "win"}

_ALIASES = {
    "control": "ctrl", "ctl": "ctrl", "cmd": "ctrl", "command": "ctrl", "⌘": "ctrl", "^": "ctrl",
    "option": "alt", "opt": "alt", "menu": "alt", "altgr": "alt",
    "super": "win", "meta": "win", "windows": "win", "start": "win", "lwin": "win",
    "return": "enter", "⏎": "enter", "esc": "escape", "del": "delete", "forwarddelete": "delete",
    "bksp": "backspace", "back": "backspace", "spacebar": "space", "pgup": "pageup", "pgdn": "pagedown",
    "page_up": "pageup", "page_down": "pagedown", "ins": "insert", "caps": "capslock",
    "arrowup": "up", "arrowdown": "down", "arrowleft": "left", "arrowright": "right",
    "plus": "=", "equal": "=", "equals": "=", "minus": "-", "dash": "-", "comma": ",", "period": ".",
    "dot": ".", "slash": "/", "backslash": "\\", "semicolon": ";", "quote": "'", "backtick": "`",
    "grave": "`", "prtsc": "printscreen", "print": "printscreen", "apps": "contextmenu",
    "rightctrl": "ctrl", "leftctrl": "ctrl", "rightshift": "shift", "leftshift": "shift",
    "rightalt": "alt", "leftalt": "alt", "rightcmd": "ctrl", "rightoption": "alt",
}

VK = {
    "ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B,
    "enter": 0x0D, "escape": 0x1B, "backspace": 0x08, "tab": 0x09, "space": 0x20,
    "delete": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, "capslock": 0x14, "printscreen": 0x2C,
    "contextmenu": 0x5D, "pause": 0x13, "numlock": 0x90, "scrolllock": 0x91,
    "volumeup": 0xAF, "volumedown": 0xAE, "mute": 0xAD, "playpause": 0xB3, "nexttrack": 0xB0, "prevtrack": 0xB1,
    ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF, "`": 0xC0,
    "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE,
}
for _c in "abcdefghijklmnopqrstuvwxyz":
    VK[_c] = ord(_c.upper())
for _d in "0123456789":
    VK[_d] = ord(_d)
for _i in range(1, 25):
    VK[f"f{_i}"] = 0x6F + _i

# 需要 KEYEVENTF_EXTENDEDKEY 的键
EXTENDED = {"delete", "insert", "home", "end", "pageup", "pagedown", "left", "up", "right", "down",
            "win", "contextmenu", "printscreen", "numlock"}


def normalize(name: str) -> str | None:
    k = name.strip().lower()
    if not k:
        return None
    k = _ALIASES.get(k, k)
    return k if k in VK else None


def parse_combo(text: str) -> list[str] | None:
    """'ctrl+shift+t' -> ['ctrl','shift','t']；'ctrl++' 视为 ctrl+=。无效返回 None。"""
    t = text.strip()
    if not t:
        return None
    if t.endswith("++"):
        t = t[:-2] + "+="
    parts = [p for p in t.split("+")] if t != "+" else ["="]
    keys: list[str] = []
    for p in parts:
        k = normalize(p)
        if k is None:
            return None
        if k not in keys:
            keys.append(k)
    # 修饰键在前
    keys.sort(key=lambda k: 0 if k in MODIFIERS else 1)
    return keys
