"""命令行语法：模型每写完一行，就解析并立即执行。

    move X Y                  click X Y [left|right|middle] [xN]     double X Y
    drag X1 Y1 X2 Y2          scroll X Y DX DY                        type "text"
    press KEY[+KEY]           hold KEY | release KEY|all              wait MS
    hold mouse [btn]          release mouse
    press #N | type #N "text" | focus #N                              （UIA 元素）
    open "记事本"             open "https://..."  open "Downloads"
    inspect X Y W H           say "..."   note "..."   done "..."
    point X Y ["label"] | point #N ["label"]                         （引导模式）
    circle X Y R   arrow X1 Y1 X2 Y2   highlight X Y W H   clear      （覆盖层画笔）
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from freefall_win.desktop.keys import normalize, parse_combo

MAX_TYPE_CHARS = 4000
MAX_WAIT_MS = 10000

# 会改变电脑状态的动作（引导模式全部拒绝）
ACTING = {"move", "click", "double", "drag", "scroll", "type", "press", "hold", "release",
          "el_press", "el_type", "el_focus", "open", "focus_window", "clipboard", "locate",
          "web_open", "web_click", "web_type", "web_back", "web_tab", "web_scroll", "web_key", "focus_screen"}
INK = {"point", "el_point", "circle", "arrow", "highlight", "clear"}


class ParseError(ValueError):
    pass


@dataclass
class Command:
    verb: str
    args: dict = field(default_factory=dict)
    raw: str = ""

    def __str__(self) -> str:
        return self.raw


def tokenize(line: str) -> list[str]:
    """空白分词；双引号字符串支持 \\" \\n \\t \\\\ 转义；中文引号也接受。"""
    line = line.replace("“", '"').replace("”", '"')
    out: list[str] = []
    i, n = 0, len(line)
    while i < n:
        c = line[i]
        if c.isspace():
            i += 1
            continue
        if c == '"':
            i += 1
            buf = []
            while i < n and line[i] != '"':
                if line[i] == "\\" and i + 1 < n:
                    nx = line[i + 1]
                    buf.append({"n": "\n", "t": "\t", '"': '"', "\\": "\\"}.get(nx, "\\" + nx))
                    i += 2
                    continue
                buf.append(line[i])
                i += 1
            i += 1  # 跳过结尾引号（缺失也容忍）
            out.append("\x00" + "".join(buf))  # \x00 标记“这是字符串”
            continue
        j = i
        while j < n and not line[j].isspace() and line[j] != '"':
            j += 1
        out.append(line[i:j])
        i = j
    return out


def _s(tok: str) -> str:
    return tok[1:] if tok.startswith("\x00") else tok


def _num(tok: str) -> float:
    try:
        v = float(_s(tok).rstrip(","))
    except ValueError:
        raise ParseError(f"不是数字: {tok!r}")
    if v != v or abs(v) > 1e6:
        raise ParseError(f"数字越界: {tok!r}")
    return v


def _nums(toks: list[str], k: int) -> list[float]:
    if len(toks) < k:
        raise ParseError(f"需要 {k} 个数字")
    return [_num(t) for t in toks[:k]]


def _text(toks: list[str]) -> str:
    if not toks:
        raise ParseError("缺少文本")
    if toks[0].startswith("\x00"):
        return _s(toks[0])
    return " ".join(_s(t) for t in toks)  # 容忍没加引号


def _elem(tok: str) -> int | None:
    m = re.fullmatch(r"#(\d{1,4})", _s(tok))
    return int(m.group(1)) if m else None


_PREFIX = re.compile(r"^\s*(?:[-*•]\s+|\d+[.)]\s+|`+)")


def clean_line(line: str) -> str:
    s = _PREFIX.sub("", line.strip())
    return s.strip().strip("`").strip()


def parse(line: str) -> Command | None:
    """解析一行。空行、代码围栏返回 None；无法识别抛 ParseError。"""
    raw = clean_line(line)
    if not raw or raw.startswith("```") or raw.startswith("#") and not raw[1:2].isdigit():
        return None
    toks = tokenize(raw)
    if not toks:
        return None
    verb = _s(toks[0]).lower().rstrip(":")
    rest = toks[1:]
    a: dict = {}

    if verb == "move":
        a["x"], a["y"] = _nums(rest, 2)
    elif verb in ("click", "tap"):
        verb = "click"
        if rest and _elem(rest[0]) is not None:
            return Command("el_press", {"id": _elem(rest[0])}, raw)
        a["x"], a["y"] = _nums(rest, 2)
        a["button"], a["count"] = "left", 1
        for t in rest[2:]:
            t = _s(t).lower()
            if t in ("left", "right", "middle"):
                a["button"] = t
            elif re.fullmatch(r"x\d", t):
                a["count"] = max(1, min(3, int(t[1:])))
    elif verb in ("double", "doubleclick", "double_click"):
        verb = "double"
        a["x"], a["y"] = _nums(rest, 2)
    elif verb in ("right", "rightclick", "right_click"):
        verb = "click"
        a["x"], a["y"] = _nums(rest, 2)
        a["button"], a["count"] = "right", 1
    elif verb == "drag":
        a["x1"], a["y1"], a["x2"], a["y2"] = _nums(rest, 4)
    elif verb == "scroll":
        a["x"], a["y"], a["dx"], a["dy"] = _nums(rest, 4)
    elif verb == "type":
        if rest and _elem(rest[0]) is not None:
            text = _text(rest[1:])
            if len(text) > MAX_TYPE_CHARS:
                raise ParseError("文本过长")
            return Command("el_type", {"id": _elem(rest[0]), "text": text}, raw)
        a["text"] = _text(rest)
        if len(a["text"]) > MAX_TYPE_CHARS:
            raise ParseError("文本过长")
    elif verb in ("press", "key", "hotkey"):
        verb = "press"
        if rest and _elem(rest[0]) is not None:
            return Command("el_press", {"id": _elem(rest[0])}, raw)
        combo = parse_combo("".join(_s(t) for t in rest))
        if not combo:
            raise ParseError(f"未知按键: {' '.join(_s(t) for t in rest)}")
        a["keys"] = combo
    elif verb == "focus":
        if not rest or _elem(rest[0]) is None:
            raise ParseError("focus 需要 #N")
        return Command("el_focus", {"id": _elem(rest[0])}, raw)
    elif verb in ("hold", "release"):
        if not rest:
            raise ParseError(f"{verb} 需要按键")
        k = _s(rest[0]).lower()
        if k == "mouse":
            a["key"] = "mouse"
            a["button"] = _s(rest[1]).lower() if len(rest) > 1 else "left"
        elif verb == "release" and k == "all":
            a["key"] = "all"
        else:
            nk = normalize(k)
            if nk is None:
                raise ParseError(f"未知按键: {k}")
            a["key"] = nk
    elif verb in ("wait", "sleep"):
        verb = "wait"
        if rest and _s(rest[0]).lower() in ("for", "gone"):
            a["cond"] = _s(rest[0]).lower()
            if len(rest) < 2:
                raise ParseError(f"wait {a['cond']} 需要目标文本")
            a["target"] = _s(rest[1])
            a["ms"] = max(200, min(MAX_WAIT_MS, int(_nums(rest[2:], 1)[0]))) if len(rest) > 2 else 8000
        else:
            a["ms"] = max(0, min(MAX_WAIT_MS, int(_nums(rest, 1)[0])))
    elif verb == "open":
        a["target"] = _text(rest)
    elif verb in ("focus_window", "switch", "window"):
        verb = "focus_window"
        a["target"] = _text(rest)
    elif verb == "screen":
        verb = "focus_screen"
        a["target"] = _text(rest)
    elif verb == "clipboard":
        a["text"] = _text(rest) if rest else None
    elif verb == "web":
        if not rest:
            raise ParseError("web 需要子命令：open / click / type / read / back")
        sub = _s(rest[0]).lower()
        sub_rest = rest[1:]
        if sub == "open":
            return Command("web_open", {"url": _text(sub_rest)}, raw)
        if sub == "click":
            return Command("web_click", {"target": _text(sub_rest)}, raw)
        if sub == "type":
            if len(sub_rest) < 2:
                raise ParseError("web type 需要目标和文本，如 web type w2 \"hello\"")
            target = _s(sub_rest[0])
            submit = False
            tail = sub_rest[1:]
            if len(tail) >= 2 and _s(tail[-1]).lower() in ("submit", "enter", "true"):
                submit = True
                tail = tail[:-1]
            text = _text(tail)
            if len(text) > MAX_TYPE_CHARS:
                raise ParseError("文本过长")
            return Command("web_type", {"target": target, "text": text, "submit": submit}, raw)
        if sub == "read":
            return Command("web_read", {}, raw)
        if sub == "back":
            return Command("web_back", {}, raw)
        if sub in ("tab", "switch"):
            return Command("web_tab", {"query": _text(sub_rest)}, raw)
        if sub == "tabs":
            return Command("web_tabs", {}, raw)
        if sub == "scroll":
            d = _s(sub_rest[0]).lower() if sub_rest else "down"
            return Command("web_scroll", {"direction": d}, raw)
        if sub == "wait":
            return Command("web_wait", {"target": _text(sub_rest)}, raw)
        if sub == "key":
            return Command("web_key", {"key": _text(sub_rest)}, raw)
        raise ParseError(f"未知 web 子命令: {sub}")
    elif verb in ("inspect", "zoom", "highlight"):
        verb = "highlight" if verb == "highlight" else "inspect"
        a["x"], a["y"], a["w"], a["h"] = _nums(rest, 4)
    elif verb in ("say", "note", "done", "todo", "check", "goal", "constraint", "think"):
        a["text"] = _text(rest) if rest else ""
    elif verb == "item":
        if not rest:
            raise ParseError("item 需要子命令：add / doing / done / block / fail")
        sub = _s(rest[0]).lower()
        sub_rest = rest[1:]
        if sub == "add":
            # item add "待办项" [expect "验证规格"]
            expect = ""
            if len(sub_rest) >= 3 and _s(sub_rest[-2]).lower() == "expect":
                expect = _s(sub_rest[-1])
                sub_rest = sub_rest[:-2]
            return Command("item_add", {"text": _text(sub_rest), "expect": expect}, raw)
        if sub in ("doing", "done", "block", "fail"):
            if not sub_rest:
                raise ParseError(f"item {sub} 需要项编号 N")
            ref = _s(sub_rest[0]).lstrip("#")
            detail = _text(sub_rest[1:]) if len(sub_rest) > 1 else ""
            return Command(f"item_{sub}", {"ref": ref, "detail": detail}, raw)
        raise ParseError(f"未知 item 子命令: {sub}")
    elif verb == "fact":
        # fact "键" "值" "来源" [auth]
        if len(rest) < 2:
            raise ParseError('fact 需要至少键与值：fact "键" "值" "来源" [auth]')
        auth = False
        tail = rest
        if len(tail) >= 3 and _s(tail[-1]).lower() in ("auth", "authoritative"):
            auth = True
            tail = tail[:-1]
        key = _s(tail[0])
        val = _s(tail[1])
        src = _text(tail[2:]) if len(tail) > 2 else "observed"
        a.update({"key": key, "value": val, "source": src, "auth": auth})
    elif verb == "verdict":
        # verdict N pass|fail "证据或差异"
        if len(rest) < 2:
            raise ParseError('verdict 需要编号与结论：verdict 1 pass "证据"')
        ref = _s(rest[0]).lstrip("#")
        res_tok = _s(rest[1]).lower()
        if res_tok not in ("pass", "fail"):
            raise ParseError("verdict 结论必须是 pass 或 fail")
        detail = _text(rest[2:]) if len(rest) > 2 else ""
        a.update({"ref": ref, "passed": res_tok == "pass", "detail": detail})
    elif verb == "ask":
        raw_q = _text(rest) if rest else ""
        parts = [x.strip() for x in re.split(r"[|｜]", raw_q) if x.strip()]
        a["question"] = parts[0] if parts else "请确认下一步如何处理？"
        a["options"] = parts[1:5]
    elif verb == "next":
        raw_items = _text(rest) if rest else ""
        a["items"] = [x.strip() for x in re.split(r"[|｜/]", raw_items) if x.strip()][:3]
    elif verb == "locate":
        if not rest:
            raise ParseError('locate 需要目标描述，如 locate "设置图标"')
        mode = "left"
        tail = rest
        if len(tail) >= 2 and _s(tail[-1]).lower() in ("left", "right", "double", "middle"):
            mode = _s(tail[-1]).lower()
            tail = tail[:-1]
        a["target"] = _text(tail)
        a["action"] = mode
    elif verb == "point":
        if rest and _elem(rest[0]) is not None:
            a["id"] = _elem(rest[0])
            a["label"] = _text(rest[1:]) if len(rest) > 1 else ""
            return Command("el_point", a, raw)
        if rest and rest[0].startswith("\x00"):
            # `point "Click the Apply button"`：独立 Grounding 定位通道语法
            return Command("locate", {"target": _s(rest[0]), "action": "left"}, raw)
        a["x"], a["y"] = _nums(rest, 2)
        a["label"] = _text(rest[2:]) if len(rest) > 2 else ""
    elif verb == "circle":
        a["x"], a["y"], a["r"] = _nums(rest, 3)
    elif verb == "arrow":
        a["x1"], a["y1"], a["x2"], a["y2"] = _nums(rest, 4)
    elif verb == "clear":
        pass
    else:
        raise ParseError(f"未知命令: {verb}")
    return Command(verb, a, raw)


def quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def describe(cmd: Command, elements: dict | None = None) -> str:
    """给人看的一句话描述（中文）。"""
    v, a = cmd.verb, cmd.args
    el = (elements or {}).get(a.get("id")) if "id" in a else None
    name = f"「{el.name}」" if el is not None and el.name else (f"#{a.get('id')}" if "id" in a else "")
    if v == "click":
        return {"left": "点击", "right": "右键点击", "middle": "中键点击"}[a["button"]] + (f" ×{a['count']}" if a["count"] > 1 else "")
    if v == "double":
        return "双击"
    if v == "move":
        return "移动指针"
    if v == "drag":
        return "拖拽"
    if v == "scroll":
        return "向下滚动" if a["dy"] > 0 else "向上滚动" if a["dy"] < 0 else "横向滚动"
    if v == "type":
        t = a["text"]
        return f"输入「{t[:24]}{'…' if len(t) > 24 else ''}」"
    if v == "press":
        return "按下 " + "+".join(k.capitalize() for k in a["keys"])
    if v == "el_press":
        return f"按下 {name}"
    if v == "el_type":
        return f"在 {name} 输入「{a['text'][:20]}」"
    if v == "el_focus":
        return f"聚焦 {name}"
    if v == "open":
        return f"打开「{a['target']}」"
    if v == "focus_window":
        return f"切换到窗口「{a['target']}」"
    if v == "focus_screen":
        return f"切换到观察屏幕「{a['target']}」"
    if v == "clipboard":
        return "读取剪贴板" if a["text"] is None else f"写入剪贴板（{len(a['text'])}字）"
    if v == "web_open":
        return f"[网页] 打开 {a['url']}"
    if v == "web_click":
        return f"[网页] 点击 {a['target']}"
    if v == "web_type":
        return f"[网页] 在 {a['target']} 输入「{a['text'][:20]}」" + ("并提交" if a.get("submit") else "")
    if v == "web_read":
        return "[网页] 读取页面内容"
    if v == "web_back":
        return "[网页] 后退"
    if v == "web_tab":
        return f"[网页] 切换到标签页 {a['query']}"
    if v == "web_tabs":
        return "[网页] 列出已打开标签页"
    if v == "web_scroll":
        return f"[网页] 滚动页面 ({a['direction']})"
    if v == "web_wait":
        return f"[网页] 等待出现「{a['target']}」"
    if v == "web_key":
        return f"[网页] 按键 {a['key']}"
    if v == "todo":
        return f"登记待办：{a['text']}"
    if v == "check":
        return f"完成待办：{a['text']}"
    if v == "ask":
        return f"向用户确认：{a['question']}"
    if v == "think":
        return f"💭 {a['text']}"
    if v == "goal":
        return f"设定目标：{a['text']}"
    if v == "constraint":
        return f"记录约束：{a['text']}"
    if v == "item_add":
        return f"登记待办：{a['text']}"
    if v == "item_doing":
        return f"进行中：#{a['ref']}"
    if v == "item_done":
        return f"☑ 完成第 {a['ref']} 项" + (f"：{a['detail'][:30]}" if a.get("detail") else "")
    if v == "item_block":
        return f"⏸ 阻塞第 {a['ref']} 项" + (f"：{a['detail'][:30]}" if a.get("detail") else "")
    if v == "item_fail":
        return f"✕ 失败第 {a['ref']} 项" + (f"：{a['detail'][:30]}" if a.get("detail") else "")
    if v == "fact":
        return f"记录事实：{a['key']}={a['value']}"
    if v == "verdict":
        return f"{'✓ 复核通过' if a['passed'] else '✕ 复核未过'} #{a['ref']}" + (f"：{a['detail'][:30]}" if a.get("detail") else "")
    if v == "wait":
        if a.get("cond") == "for":
            return f"等待出现「{a['target']}」"
        if a.get("cond") == "gone":
            return f"等待消失「{a['target']}」"
        return f"等待 {a['ms']}ms"
    if v == "hold":
        return f"按住 {a['key']}"
    if v == "release":
        return f"松开 {a['key']}"
    if v == "say":
        return a["text"]
    if v == "done":
        return "完成：" + a["text"]
    if v == "inspect":
        return "放大查看区域"
    if v == "locate":
        act = {"double": "精确定位并双击", "right": "精确定位并右键"}.get(a.get("action", "left"), "精确定位并点击")
        return f"{act}「{a['target'][:24]}」"
    if v in ("point", "el_point"):
        return f"指向 {a.get('label') or name}"
    return cmd.raw
