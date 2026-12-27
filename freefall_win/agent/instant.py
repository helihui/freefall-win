"""即时命令：不调模型、零延迟（约 1 毫秒）的中英文小语法。命中后转成普通命令行，照样过安全门和模式。

    打开 记事本 / open notepad          向下滚动 [3] / scroll down [3]
    下一个标签 / next tab               放大 / zoom in
    按 ctrl+t / press ctrl+t            点击 / 双击 / 右键（在你的指针处）
    输入 你好 / type hello              再来一次 / again / 再多一点 / a little more
    复制 粘贴 撤销 重做 全选 保存 刷新 返回 前进 新标签 关闭标签 关闭窗口 切换窗口 显示桌面 截图
其它一切（包括“打开设置并开启深色模式”这种复合句）都交给模型。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

from freefall_win.agent.commands import MAX_TYPE_CHARS, quote
from freefall_win.desktop.keys import parse_combo

REPEAT_WINDOW_S = 15.0
NOTCH_PX = 120
DEFAULT_NOTCHES = 3

_TASKY_EN = re.compile(r"\b(and|then|in|into|on|onto|to|with|for|from|at|about|after|before|until|so|that|which|if)\b|[,;:!?]", re.I)
_TASKY_ZH = re.compile(r"(并且|然后|再去|之后|接着|并|和|跟|给|在|里|中|把|帮我|，|。|；|！|？)")
_POLITE = re.compile(r"^(?:please\s+|hey\s+freefall[,\s]+|freefall[,\s]+|can you\s+|could you\s+|请|麻烦|帮我|帮忙|给我)+", re.I)
_ARTICLE = re.compile(r"^(a|an|the|my|some|this|that|new)\b", re.I)

_SHORTCUTS = {
    # 中文
    "复制": "ctrl+c", "粘贴": "ctrl+v", "剪切": "ctrl+x", "撤销": "ctrl+z", "撤回": "ctrl+z", "重做": "ctrl+y",
    "全选": "ctrl+a", "保存": "ctrl+s", "刷新": "f5", "返回": "alt+left", "后退": "alt+left", "前进": "alt+right",
    "新标签": "ctrl+t", "新标签页": "ctrl+t", "新建标签页": "ctrl+t", "关闭标签": "ctrl+w", "关闭标签页": "ctrl+w",
    "关闭窗口": "alt+f4", "切换窗口": "alt+tab", "显示桌面": "win+d", "截图": "win+shift+s", "截屏": "win+shift+s",
    "查找": "ctrl+f", "搜索": "ctrl+f", "最小化": "win+down", "最大化": "win+up", "下一页": "pagedown",
    "上一页": "pageup", "回到顶部": "ctrl+home", "到顶部": "ctrl+home", "到底部": "ctrl+end", "回车": "enter",
    "确定": "enter", "取消": "escape", "退出全屏": "escape", "全屏": "f11", "地址栏": "ctrl+l", "重新打开标签": "ctrl+shift+t",
    "锁屏": "win+l", "任务视图": "win+tab", "打开开始菜单": "win", "开始菜单": "win",
    "放大": "ctrl+=", "缩小": "ctrl+-", "恢复缩放": "ctrl+0", "下一个标签": "ctrl+tab", "下一个标签页": "ctrl+tab",
    "上一个标签": "ctrl+shift+tab", "上一个标签页": "ctrl+shift+tab",
    "关闭这个窗口": "alt+f4", "关闭当前窗口": "alt+f4", "关闭当前标签": "ctrl+w", "关闭这个标签": "ctrl+w",
    "新建对话": "ctrl+shift+o", "清空输入框": "ctrl+a+backspace", "清屏": "ctrl+l",
    "保存文件": "ctrl+s", "另存为": "ctrl+shift+s", "打开文件": "ctrl+o", "新建文件": "ctrl+n",
    "最大化窗口": "win+up", "最小化窗口": "win+down", "切换上一个窗口": "alt+tab", "切换应用": "alt+tab",
    "网页刷新": "f5", "网页后退": "alt+left", "网页前进": "alt+right", "上一首": "prevtrack", "下一首": "nexttrack",
    "暂停播放": "playpause", "继续播放": "playpause", "静音": "mute", "调大音量": "volumeup", "调小音量": "volumedown",
    # English
    "copy": "ctrl+c", "paste": "ctrl+v", "cut": "ctrl+x", "undo": "ctrl+z", "redo": "ctrl+y", "select all": "ctrl+a",
    "save": "ctrl+s", "refresh": "f5", "reload": "f5", "go back": "alt+left", "back": "alt+left", "go forward": "alt+right",
    "forward": "alt+right", "new tab": "ctrl+t", "close tab": "ctrl+w", "close window": "alt+f4", "switch window": "alt+tab",
    "show desktop": "win+d", "screenshot": "win+shift+s", "find": "ctrl+f", "minimize": "win+down", "maximize": "win+up",
    "page down": "pagedown", "page up": "pageup", "zoom in": "ctrl+=", "zoom out": "ctrl+-", "reset zoom": "ctrl+0",
    "next tab": "ctrl+tab", "previous tab": "ctrl+shift+tab", "prev tab": "ctrl+shift+tab", "reopen tab": "ctrl+shift+t",
    "full screen": "f11", "fullscreen": "f11", "lock screen": "win+l",
}

_SCROLL_EN = re.compile(r"^scroll\s+(up|down)(?:\s+(?:by\s+)?(\d{1,2})(?:\s+(?:times|notches|steps|lines))?|\s+(a\s+(?:little\s+)?bit|a\s+little|a\s+lot|more))?$", re.I)
_SCROLL_ZH = re.compile(r"^(?:向|往)?(上|下)(?:滚动?|滑动?|翻)(?:动)?\s*(\d{1,2}|一点|一下|很多|一些|多一点)?(?:下|次|格|页)?$")
_CLICK_EN = re.compile(r"^(double[\s-]?click|right[\s-]?click|click)(?:\s+(?:here|there|it|that))?$", re.I)
_CLICK_ZH = re.compile(r"^(双击|右键(?:点击|单击)?|右击|点击|单击|点一下|点这里|点那里|点它)(?:一下|这里|那里)?$")
_REPEAT = re.compile(r"^(?:(again|once\s+more|one\s+more\s+time|keep\s+going|keep\s+scrolling|more|再来一次|再来|继续|继续滚|再滚|再滚一下|还要)"
                     r"|((?:a\s+)?(?:little|tiny|bit)(?:\s+bit)?\s+more|再多一点|再一点|多一点|一点点))$", re.I)


@dataclass(frozen=True)
class Intent:
    kind: str  # open | scroll | press | click | type | repeat
    text: str = ""
    keys: tuple[str, ...] = ()
    dx: int = 0
    dy: int = 0
    button: str = "left"
    count: int = 1
    scale: float = 1.0


def _clean(text: str) -> str:
    s = text.strip().replace("’", "'")
    s = _POLITE.sub("", s).strip()
    s = re.sub(r"(\s+please|吧|一下吧|谢谢)$", "", s, flags=re.I)
    return s.rstrip(" .!。！").strip()


def _quoted(s: str) -> str | None:
    s = s.strip()
    pairs = {'"': '"', "'": "'", "“": "”", "「": "」", "‘": "’"}
    if len(s) >= 2 and s[0] in pairs and s[-1] == pairs[s[0]]:
        return s[1:-1]
    return None


def match(text: str, *, last_scroll: tuple[float, int, int] | None = None, now: float | None = None) -> Intent | None:
    if not isinstance(text, str) or "\n" in text.strip() or len(text) > MAX_TYPE_CHARS + 16:
        return None
    s = _clean(text)
    if not s:
        return None
    low = s.lower()

    # 输入 / type
    m = re.match(r"^(?:type|输入|打字|键入)[\s:：]*(.+)$", s, re.I)
    if m:
        rest = m.group(1).strip()
        q = _quoted(rest)
        if q is None:
            if _ARTICLE.match(rest) or _TASKY_EN.search(rest) and re.match(r"^type", s, re.I):
                return None
            if re.match(r"^(输入|打字|键入)", s) and re.search(r"(一段|一个|一封|回复|内容)", rest):
                return None
            q = rest
        if q and len(q) <= MAX_TYPE_CHARS and q.isprintable():
            return Intent("type", text=q)
        return None

    # 打开 / open
    m = re.match(r"^(?:open|launch|start|打开|启动|运行)\s*(.+)$", s, re.I)
    if m:
        name = m.group(1).strip()
        name = re.sub(r"^(the|my)\s+", "", name, flags=re.I)
        name = re.sub(r"\s+(app|application)$", "", name, flags=re.I)
        name = re.sub(r"(应用|软件|程序|这个应用)$", "", name).strip()
        q = _quoted(name)
        if q:
            name = q
        if (not name or len(name) > 60 or len(name.split()) > 4 or _ARTICLE.match(name)
                or _TASKY_EN.search(name) or _TASKY_ZH.search(name)
                or name.lower() in {"tab", "window", "it", "this", "that", "up", "a new tab", "new tab", "它", "这个", "那个"}):
            if name.lower() in ("new tab", "a new tab"):
                return Intent("press", keys=("ctrl", "t"))
            return None
        return Intent("open", text=name)

    # 固定快捷操作
    key = low.replace("一下", "").strip() if low not in _SHORTCUTS else low
    if key in _SHORTCUTS:
        return Intent("press", keys=tuple(parse_combo(_SHORTCUTS[key]) or ()))

    # 滚动
    m = _SCROLL_EN.match(low)
    if m:
        sign = 1 if m.group(1) == "down" else -1
        n = DEFAULT_NOTCHES
        if m.group(2):
            n = int(m.group(2))
        elif m.group(3):
            n = 8 if "lot" in m.group(3) else DEFAULT_NOTCHES if m.group(3) == "more" else 1
        return Intent("scroll", dy=sign * max(1, min(30, n)) * NOTCH_PX)
    m = _SCROLL_ZH.match(s)
    if m:
        sign = 1 if m.group(1) == "下" else -1
        w = m.group(2) or ""
        n = int(w) if w.isdigit() else 8 if w == "很多" else 1 if w in ("一点", "一下") else DEFAULT_NOTCHES
        return Intent("scroll", dy=sign * max(1, min(30, n)) * NOTCH_PX)

    # 按键
    m = re.match(r"^(?:press|按下?|敲)\s*(.+?)(?:\s*(?:键|key|keys))?$", s, re.I)
    if m:
        chord = re.sub(r"^the\s+", "", m.group(1).strip(), flags=re.I)
        words = chord.replace("+", " ").replace("加", " ").split()
        if 0 < len(words) <= 5:
            keys = parse_combo("+".join(words))
            if keys:
                return Intent("press", keys=tuple(keys))
        return None

    # 点击
    m = _CLICK_EN.match(low) or _CLICK_ZH.match(s)
    if m:
        w = m.group(1).replace("-", "").replace(" ", "").lower()
        if w in ("doubleclick", "双击"):
            return Intent("click", count=2)
        if w.startswith("rightclick") or w.startswith("右"):
            return Intent("click", button="right")
        return Intent("click")

    m = _REPEAT.match(low)
    if m and last_scroll is not None and now is not None:
        t, dx, dy = last_scroll
        if 0 <= now - t <= REPEAT_WINDOW_S and (dx or dy):
            return Intent("repeat", dx=dx, dy=dy, scale=0.5 if m.group(2) else 1.0)
    return None


def _scaled(v: int, k: float) -> int:
    if not v:
        return 0
    return int(math.copysign(max(40, round(abs(v) * k)), v))


class InstantError(ValueError):
    pass


def plan(intent: Intent, width: int, height: int, pointer: tuple[int, int] | None = None) -> list[str]:
    """把意图变成截图像素坐标下的命令行。"""
    x, y = pointer if pointer is not None else (width // 2, height // 2)
    k = intent.kind
    if k == "scroll":
        return [f"scroll {x} {y} {intent.dx} {intent.dy}"]
    if k == "repeat":
        return [f"scroll {x} {y} {_scaled(intent.dx, intent.scale)} {_scaled(intent.dy, intent.scale)}"]
    if k == "press":
        return ["press " + "+".join(intent.keys)]
    if k == "type":
        return ["type " + quote(intent.text)]
    if k == "open":
        return ["open " + quote(intent.text)]
    if k == "click":
        if pointer is None:
            raise InstantError("把指针移到要点的位置，再说“点击”")
        if intent.count == 2:
            return [f"double {x} {y}"]
        return [f"click {x} {y}" + (" right" if intent.button == "right" else "")]
    raise InstantError(k)
