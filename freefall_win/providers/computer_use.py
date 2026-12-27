"""三大原生 Computer Use 协议适配器（全部流式、零 SDK）：
- GeminiComputerUse   : Gemini `computerUse` 工具（ENVIRONMENT_DESKTOP，0-999 网格 -> 截图像素）
- OpenAIComputerUse   : OpenAI Responses API `/v1/responses` + `computer_use_preview` 工具
- AnthropicComputerUse: Anthropic Messages API + `computer_20250124` 工具

每个适配器对外都实现相同的 `Provider.stream(system, messages, stop)` 接口，
流式产出标准 Freefall 命令行，无缝复用安全门、伴随光标、演练/后台/驾驶模式。
"""
from __future__ import annotations

import json
import math
import re
import threading
from typing import Any, Iterator, Mapping

from freefall_win.agent.commands import MAX_TYPE_CHARS, MAX_WAIT_MS, quote
from freefall_win.desktop.keys import normalize
from freefall_win.providers.llm import Msg, Provider, ProviderError, _b64, _scrub

_CU_KEY_ALIASES = {
    "control_l": "ctrl", "control_r": "ctrl", "ctrl_l": "ctrl", "ctrl_r": "ctrl",
    "shift_l": "shift", "shift_r": "shift", "alt_l": "alt", "alt_r": "alt",
    "super_l": "win", "super_r": "win", "meta_l": "win", "meta_r": "win",
    "caps_lock": "capslock", "arrow_left": "left", "arrow_right": "right",
    "arrow_up": "up", "arrow_down": "down", "kp_enter": "enter", "linefeed": "enter",
    "prior": "pageup", "next": "pagedown", "bracketleft": "[", "bracketright": "]",
    "apostrophe": "'", "grave": "`", "minus": "-", "equal": "=", "plus": "=",
    "period": ".", "comma": ",", "slash": "/", "backslash": "\\", "semicolon": ";",
    "return": "enter", "escape": "escape", "backspace": "backspace", "tab": "tab",
    "page_up": "pageup", "page_down": "pagedown", "space": "space",
}


def _norm_key(raw: str) -> str | None:
    if not isinstance(raw, str):
        return None
    if raw == " ":
        return "space"
    t = raw.strip().lower()
    if not t:
        return None
    t = _CU_KEY_ALIASES.get(t, t)
    return normalize(t)


def _norm_combo(raw: str | list[str]) -> str | None:
    parts = [p for p in re.split(r"[+\s]+", raw) if p] if isinstance(raw, str) else [str(p) for p in raw]
    out = []
    for p in parts:
        k = _norm_key(p)
        if not k:
            return None
        if k not in out:
            out.append(k)
    return "+".join(out) if out else None


def _frame_dims(messages: list[Msg]) -> tuple[int, int]:
    """从上下文里提取当前截图宽高（Screenshot: WxH px），兜底 1280x720。"""
    for m in reversed(messages):
        hit = re.search(r"Screenshot:\s*(\d+)x(\d+)\s*px", m.text)
        if hit:
            return int(hit.group(1)), int(hit.group(2))
    return 1280, 720


def _denorm(val: Any, size: int, grid: int = 1000) -> int | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
        return None
    c = max(0.0, min(float(grid - 1), float(val)))
    return max(0, min(size - 1, int((c / float(grid)) * size)))


# ============================================================================
# 1. Gemini Computer Use (ENVIRONMENT_DESKTOP)
# ============================================================================

def gemini_action_to_lines(name: str, args: Mapping[str, Any] | None, width: int, height: int) -> list[str]:
    action = (name or "").strip().lower()
    d = args if isinstance(args, Mapping) else {}

    safety = d.get("safety_decision")
    if isinstance(safety, Mapping):
        dec = str(safety.get("decision", "")).lower()
        exp = str(safety.get("explanation") or "").strip()
        if dec in ("blocked", "require_confirmation"):
            return [f"say {quote((exp or action)[:120])}"]

    def xy(xk="x", yk="y"):
        if xk in d and yk in d:
            x, y = _denorm(d[xk], width), _denorm(d[yk], height)
            if x is not None and y is not None:
                return x, y
        return None

    if action in ("click", "click_at"):
        p = xy()
        return [f"click {p[0]} {p[1]}"] if p else []
    if action == "double_click":
        p = xy()
        return [f"double {p[0]} {p[1]}"] if p else []
    if action == "triple_click":
        p = xy()
        return [f"click {p[0]} {p[1]} left x3"] if p else []
    if action == "right_click":
        p = xy()
        return [f"click {p[0]} {p[1]} right"] if p else []
    if action == "middle_click":
        p = xy()
        return [f"click {p[0]} {p[1]} middle"] if p else []
    if action in ("move", "hover_at"):
        p = xy()
        return [f"move {p[0]} {p[1]}"] if p else []
    if action == "drag_and_drop":
        p1 = xy("start_x", "start_y") or xy("x", "y")
        p2 = xy("end_x", "end_y") or xy("destination_x", "destination_y")
        return [f"drag {p1[0]} {p1[1]} {p2[0]} {p2[1]}"] if p1 and p2 else []
    if action in ("scroll", "scroll_at", "scroll_document"):
        p = xy() or (width // 2, height // 2)
        direction = str(d.get("direction", "down")).lower()
        raw_mag = d.get("magnitude_in_pixels", d.get("magnitude", 300))
        mag = max(80, _denorm(raw_mag, height if direction in ("up", "down") else width) or 300)
        dx, dy = {"down": (0, mag), "up": (0, -mag), "right": (mag, 0), "left": (-mag, 0)}.get(direction, (0, mag))
        return [f"scroll {p[0]} {p[1]} {dx} {dy}"]
    if action in ("type", "type_text_at"):
        lines: list[str] = []
        p = xy()
        if p:
            lines.append(f"click {p[0]} {p[1]}")
        if d.get("clear_before_typing"):
            lines += ["press ctrl+a", "press delete"]
        txt = d.get("text")
        if isinstance(txt, str) and txt:
            for i in range(0, len(txt), MAX_TYPE_CHARS):
                lines.append(f"type {quote(txt[i:i + MAX_TYPE_CHARS])}")
        if d.get("press_enter"):
            lines.append("press enter")
        return lines
    if action == "press_key":
        k = _norm_key(str(d.get("key", "")))
        return [f"press {k}"] if k else []
    if action in ("hotkey", "key_combination"):
        combo = _norm_combo(d.get("keys", ""))
        return [f"press {combo}"] if combo else []
    if action == "key_down":
        k = _norm_key(str(d.get("key", "")))
        return [f"hold {k}"] if k else []
    if action == "key_up":
        k = _norm_key(str(d.get("key", "")))
        return [f"release {k}"] if k else []
    if action in ("wait", "wait_5_seconds"):
        sec = 5.0 if action == "wait_5_seconds" else float(d.get("seconds", 1))
        return [f"wait {max(0, min(MAX_WAIT_MS, int(sec * 1000)))}"]
    if action == "go_back":
        return ["press alt+left"]
    if action == "go_forward":
        return ["press alt+right"]
    if action == "navigate" and d.get("url"):
        return [f"open {quote(str(d['url']))}"]
    if action == "open_web_browser":
        return ['open "https://www.bing.com"']
    if action == "mouse_down":
        btn = str(d.get("button", "left")).lower()
        p = xy()
        return ([f"move {p[0]} {p[1]}"] if p else []) + [f"hold mouse {btn}"]
    if action == "mouse_up":
        return ["release mouse"]
    return [f"say {quote(f'未支持的 Gemini 动作: {action}')}"]


class GeminiComputerUse(Provider):
    def stream(self, system: str, messages: list[Msg], stop: threading.Event) -> Iterator[str]:
        if not self.key:
            raise ProviderError("没有 Gemini 的 API Key，请在设置里填写")
        width, height = _frame_dims(messages)
        contents = []
        for m in messages:
            parts = [{"inline_data": {"mime_type": "image/jpeg", "data": _b64(i)}} for i in m.images]
            parts.append({"text": m.text})
            contents.append({"role": "model" if m.role == "assistant" else "user", "parts": parts})
        body = {
            "systemInstruction": {"parts": [{"text": "Operate this Windows desktop to finish the user's task using the computerUse tool. Reply in the user's language when done."}]},
            "contents": contents,
            "tools": [{"computerUse": {"environment": "ENVIRONMENT_DESKTOP"}}],
            "generationConfig": {"temperature": self.s.temperature, "maxOutputTokens": 1200},
        }
        headers = {"x-goog-api-key": self.key, "content-type": "application/json"}
        url = f"{self.base}/models/{self.model}:streamGenerateContent?alt=sse"
        emitted_action = False
        text_buf: list[str] = []
        for ev in self._sse(url, headers, body, [], stop):
            if ev.get("error"):
                raise ProviderError(f"{self.name}: {_scrub(json.dumps(ev['error'], ensure_ascii=False), self.key)}")
            for cand in ev.get("candidates") or []:
                for part in (cand.get("content") or {}).get("parts") or []:
                    if part.get("thought"):
                        continue
                    fc = part.get("functionCall")
                    if isinstance(fc, Mapping):
                        for line in gemini_action_to_lines(fc.get("name", ""), fc.get("args"), width, height):
                            emitted_action = True
                            yield line + "\n"
                    elif part.get("text"):
                        text_buf.append(part["text"])
        if not emitted_action and text_buf:
            summary = " ".join("".join(text_buf).split())[:180]
            yield f"say {quote(summary)}\n"
            yield f"done {quote(summary)}\n"


# ============================================================================
# 2. OpenAI Computer Use (Responses API `/v1/responses`)
# ============================================================================

def openai_cu_action_to_lines(act: Mapping[str, Any]) -> list[str]:
    kind = str(act.get("type", "")).lower()
    if kind == "click":
        btn = str(act.get("button", "left")).lower()
        btn = btn if btn in ("left", "right", "middle") else "left"
        return [f"click {int(act['x'])} {int(act['y'])} {btn}"]
    if kind == "double_click":
        return [f"double {int(act['x'])} {int(act['y'])}"]
    if kind == "move":
        return [f"move {int(act['x'])} {int(act['y'])}"]
    if kind == "drag":
        path = act.get("path") or []
        if len(path) >= 2:
            p1, p2 = path[0], path[-1]
            return [f"drag {int(p1['x'])} {int(p1['y'])} {int(p2['x'])} {int(p2['y'])}"]
        return []
    if kind == "scroll":
        return [f"scroll {int(act.get('x', 0))} {int(act.get('y', 0))} {int(act.get('scroll_x', 0))} {int(act.get('scroll_y', 0))}"]
    if kind == "type":
        txt = str(act.get("text", ""))
        return [f"type {quote(txt[:MAX_TYPE_CHARS])}"] if txt else []
    if kind == "keypress":
        combo = _norm_combo(act.get("keys") or [])
        return [f"press {combo}"] if combo else []
    if kind == "wait":
        ms = max(0, min(MAX_WAIT_MS, int(act.get("ms", 1000))))
        return [f"wait {ms}"]
    if kind == "screenshot":
        return ["wait 200"]
    return []


class OpenAIComputerUse(Provider):
    def stream(self, system: str, messages: list[Msg], stop: threading.Event) -> Iterator[str]:
        if not self.key and self.s.preset.needs_key:
            raise ProviderError("没有 OpenAI 的 API Key，请在设置里填写")
        width, height = _frame_dims(messages)
        use_tool = "computer-use" in self.model.lower()
        items = []
        for m in messages:
            if m.role == "user":
                parts: list[dict] = [{"type": "input_text", "text": m.text}]
                for img in m.images:
                    parts.append({"type": "input_image", "image_url": "data:image/jpeg;base64," + _b64(img)})
                items.append({"role": "user", "content": parts})
            else:
                items.append({"role": "assistant", "content": [{"type": "output_text", "text": m.text}]})
        body: dict[str, Any] = {
            "model": self.model,
            "instructions": (
                "Operate this Windows desktop to finish the user's task using the computer tool. Reply concisely in the user's language when finished."
                if use_tool else system
            ),
            "input": items,
            "stream": True,
            "store": False,
            "max_output_tokens": 1600,
        }
        optional = ["truncation", "reasoning"]
        if use_tool:
            body["tools"] = [{"type": "computer_use_preview", "display_width": width, "display_height": height, "environment": "windows"}]
            body["truncation"] = "auto"
            body["reasoning"] = {"summary": "concise"}
        headers = {"content-type": "application/json"}
        if self.key:
            headers["authorization"] = f"Bearer {self.key}"

        emitted_action = False
        text_buf: list[str] = []
        for ev in self._sse(f"{self.base}/responses", headers, body, optional, stop):
            kind = ev.get("type", "")
            if kind == "response.output_text.delta":
                delta = ev.get("delta", "")
                if use_tool:
                    text_buf.append(delta)
                else:
                    yield delta
            elif kind == "response.output_item.done":
                item = ev.get("item") or {}
                if item.get("type") == "computer_call" and isinstance(item.get("action"), Mapping):
                    for line in openai_cu_action_to_lines(item["action"]):
                        emitted_action = True
                        yield line + "\n"
            elif kind in ("error", "response.failed"):
                err = ev.get("error") or (ev.get("response") or {}).get("error") or kind
                raise ProviderError(f"{self.name}: {_scrub(str(err), self.key)}")
        if use_tool and not emitted_action and text_buf:
            summary = " ".join("".join(text_buf).split())[:180]
            yield f"say {quote(summary)}\n"
            yield f"done {quote(summary)}\n"


# ============================================================================
# 3. Anthropic Computer Use (`computer_20250124`)
# ============================================================================

def anthropic_cu_action_to_lines(inp: Mapping[str, Any]) -> list[str]:
    action = str(inp.get("action", "")).lower()
    coord = inp.get("coordinate")
    pt = (int(coord[0]), int(coord[1])) if isinstance(coord, (list, tuple)) and len(coord) >= 2 else None

    if action == "left_click":
        return [f"click {pt[0]} {pt[1]}"] if pt else []
    if action == "right_click":
        return [f"click {pt[0]} {pt[1]} right"] if pt else []
    if action == "middle_click":
        return [f"click {pt[0]} {pt[1]} middle"] if pt else []
    if action == "double_click":
        return [f"double {pt[0]} {pt[1]}"] if pt else []
    if action == "triple_click":
        return [f"click {pt[0]} {pt[1]} left x3"] if pt else []
    if action == "mouse_move":
        return [f"move {pt[0]} {pt[1]}"] if pt else []
    if action == "left_click_drag":
        sc = inp.get("start_coordinate")
        p1 = (int(sc[0]), int(sc[1])) if isinstance(sc, (list, tuple)) and len(sc) >= 2 else None
        if p1 and pt:
            return [f"drag {p1[0]} {p1[1]} {pt[0]} {pt[1]}"]
        return []
    if action == "scroll":
        p = pt or (640, 360)
        d = str(inp.get("scroll_direction", "down")).lower()
        amt = int(inp.get("scroll_amount", 3)) * 120
        dx, dy = {"down": (0, amt), "up": (0, -amt), "right": (amt, 0), "left": (-amt, 0)}.get(d, (0, amt))
        return [f"scroll {p[0]} {p[1]} {dx} {dy}"]
    if action == "type":
        txt = str(inp.get("text", ""))
        return [f"type {quote(txt[:MAX_TYPE_CHARS])}"] if txt else []
    if action == "key":
        combo = _norm_combo(str(inp.get("text", "")))
        return [f"press {combo}"] if combo else []
    if action == "hold_key":
        k = _norm_key(str(inp.get("text", "")))
        dur = min(MAX_WAIT_MS, int(float(inp.get("duration", 0.5)) * 1000))
        return [f"hold {k}", f"wait {dur}", f"release {k}"] if k else []
    if action == "left_mouse_down":
        return ([f"move {pt[0]} {pt[1]}"] if pt else []) + ["hold mouse left"]
    if action == "left_mouse_up":
        return ["release mouse"]
    if action == "wait":
        dur = min(MAX_WAIT_MS, int(float(inp.get("duration", 1.0)) * 1000))
        return [f"wait {dur}"]
    if action == "screenshot":
        return ["wait 150"]
    return []


class AnthropicComputerUse(Provider):
    def stream(self, system: str, messages: list[Msg], stop: threading.Event) -> Iterator[str]:
        if not self.key:
            raise ProviderError("没有 Anthropic 的 API Key，请在设置里填写")
        width, height = _frame_dims(messages)
        msgs = []
        for m in messages:
            if m.images and m.role == "user":
                parts = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": _b64(i)}}
                         for i in m.images]
                parts.append({"type": "text", "text": m.text})
                msgs.append({"role": "user", "content": parts})
            else:
                msgs.append({"role": m.role, "content": m.text})
        body = {
            "model": self.model,
            "system": "Operate this Windows desktop to finish the user's task using the computer tool. Reply concisely in the user's language when done.",
            "messages": msgs,
            "tools": [{"type": "computer_20250124", "name": "computer", "display_width_px": width, "display_height_px": height}],
            "max_tokens": 1200,
            "stream": True,
        }
        headers = {
            "x-api-key": self.key,
            "anthropic-version": "2023-06-01",
            "anthropic-beta": "computer-use-2025-01-25",
            "content-type": "application/json",
        }
        emitted_action = False
        text_buf: list[str] = []
        cur_tool_json = ""
        in_tool = False
        for ev in self._sse(f"{self.base}/messages", headers, body, [], stop):
            et = ev.get("type", "")
            if et == "error":
                raise ProviderError(f"{self.name}: {_scrub(json.dumps(ev.get('error'), ensure_ascii=False), self.key)}")
            elif et == "content_block_start":
                blk = ev.get("content_block") or {}
                in_tool = blk.get("type") == "tool_use"
                cur_tool_json = ""
            elif et == "content_block_delta":
                delta = ev.get("delta") or {}
                if delta.get("type") == "text_delta" and delta.get("text"):
                    text_buf.append(delta["text"])
                elif delta.get("type") == "input_json_delta" and in_tool:
                    cur_tool_json += delta.get("partial_json", "")
            elif et == "content_block_stop" and in_tool:
                in_tool = False
                try:
                    inp = json.loads(cur_tool_json or "{}")
                    for line in anthropic_cu_action_to_lines(inp):
                        emitted_action = True
                        yield line + "\n"
                except ValueError:
                    pass
        if not emitted_action and text_buf:
            summary = " ".join("".join(text_buf).split())[:180]
            yield f"say {quote(summary)}\n"
            yield f"done {quote(summary)}\n"
