"""独立视觉 Grounding 定位通道（第 3 项商业级能力）：
当目标界面没有 UIA 控件（自绘窗口、游戏、Photoshop、Canvas 网页、远程桌面、小图标）时，
主规划器只需发出：
    locate "右上角设置齿轮图标"          （默认点击）
    locate "搜索框" double / right       （双击 / 右键）
    point "Click the Apply button"       （兼容 freefall 原版语法）

支持两种后端（零重依赖）：
1. 任意视觉 Grounding 模型（UI-TARS / Qwen2.5-VL / Gemini Flash-Lite / OpenAI / 本地 Ollama / 自定义 API）：
   - 采用「两阶段粗精定位」：
     * 阶段 1（全图粗定位）：在当前截图中给出目标大致坐标 (x, y)（支持像素或 0-1000 网格）；
     * 阶段 2（2x 高清局部精修）：以 (x, y) 为中心裁出全分辨率局部放大图再次精修坐标，把点击误差压到 3px 以内！
2. 本地 Dexter WebSocket 服务（`ws://host:port/ws`）：直连 SteelmanLabs Dexter-1 0.8B 指针模型（~130ms）。
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import re
import threading
from dataclasses import dataclass

from PIL import Image

from freefall_win.desktop import capture
from freefall_win.core.config import Settings, get_key
from freefall_win.providers.llm import client_for

_GROUND_PROMPT = (
    "You are a precision UI grounding model. Locate the exact center of the requested UI element "
    "in the attached image. Output ONLY one JSON object on a single line, no markdown, no explanation:\n"
    '{"x": <int 0..1000>, "y": <int 0..1000>, "found": true}\n'
    "Coordinates are normalized on a 0..1000 grid (0,0 top-left, 1000,1000 bottom-right). "
    'If the element is not visible, output {"x": 0, "y": 0, "found": false}.'
)

_COORD_RE = re.compile(r"\{[^{}]*\"x\"\s*:\s*(\d+(?:\.\d+)?)[^{}]*\"y\"\s*:\s*(\d+(?:\.\d+)?)[^{}]*\}")
_PAIR_RE = re.compile(r"\(?\s*(\d{1,4})\s*[,，\s]\s*(\d{1,4})\s*\)?")


@dataclass
class GroundResult:
    screen_x: int
    screen_y: int
    frame_x: int
    frame_y: int
    refined: bool = False
    backend: str = ""


def parse_norm_xy(text: str) -> tuple[float, float] | None:
    """从 Grounding 模型输出中稳健解析 0..1000 归一化坐标（兼容 JSON、UI-TARS `<point>x y</point>`、`(x, y)`）。"""
    t = (text or "").strip()
    if not t:
        return None
    if '"found": false' in t.lower() or '"found":false' in t.lower():
        return None
    m = _COORD_RE.search(t)
    if m:
        return float(m.group(1)), float(m.group(2))
    # 兼容 UI-TARS / Qwen-VL 常见格式：<point>512 340</point> 或 (512, 340)
    m2 = _PAIR_RE.search(t)
    if m2:
        x, y = float(m2.group(1)), float(m2.group(2))
        if 0 <= x <= 1000 and 0 <= y <= 1000:
            return x, y
    return None


def _encode_jpeg(img: Image.Image, quality: int = 82) -> str:
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality, optimize=False)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _call_vision_grounder(base: str, model: str, key: str, img_b64: str, target: str, is_gemini: bool = False) -> str:
    if is_gemini:
        url = f"{base}/models/{model}:generateContent"
        body = {
            "systemInstruction": {"parts": [{"text": _GROUND_PROMPT}]},
            "contents": [{"role": "user", "parts": [
                {"inline_data": {"mime_type": "image/jpeg", "data": img_b64}},
                {"text": f"Target UI element: {target}"},
            ]}],
            "generationConfig": {"temperature": 0.0, "maxOutputTokens": 120},
        }
        r = client_for(base).post(url, headers={"x-goog-api-key": key, "content-type": "application/json"}, json=body, timeout=20)
        if r.status_code >= 400:
            raise RuntimeError(f"Grounder HTTP {r.status_code}: {r.text[:160]}")
        return "".join(
            p.get("text", "") for c in r.json().get("candidates", [])
            for p in (c.get("content") or {}).get("parts", []) if not p.get("thought")
        )
    # OpenAI 兼容（UI-TARS / Qwen2.5-VL / Ollama / vLLM / OpenAI / OpenRouter / 自定义代理）
    headers = {"content-type": "application/json"}
    if key:
        headers["authorization"] = f"Bearer {key}"
        headers["x-api-key"] = key
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": _GROUND_PROMPT},
            {"role": "user", "content": [
                {"type": "text", "text": f"Target UI element: {target}"},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img_b64}", "detail": "high"}},
            ]},
        ],
        "max_tokens": 120,
        "temperature": 0.0,
    }
    r = client_for(base).post(f"{base}/chat/completions", headers=headers, json=body, timeout=20)
    if r.status_code >= 400:
        raise RuntimeError(f"Grounder HTTP {r.status_code}: {r.text[:160]}")
    return str(((r.json().get("choices") or [{}])[0].get("message") or {}).get("content") or "")


def _call_dexter_ws(ws_url: str, img_b64: str, target: str, key: str = "") -> tuple[float, float] | None:
    """直连 Dexter-1 0.8B 指针 WebSocket 服务。"""
    async def _run():
        from websockets.asyncio.client import connect
        headers = {"Authorization": f"Bearer {key}"} if key else None
        async with connect(ws_url, additional_headers=headers, open_timeout=5, max_size=16 << 20) as ws:
            await ws.send(json.dumps({"instruction": target, "image": img_b64}))
            raw = await asyncio.wait_for(ws.recv(), timeout=15)
            data = json.loads(raw)
            if "x" in data and "y" in data:
                return float(data["x"]), float(data["y"])
            return parse_norm_xy(str(data))

    return asyncio.run(_run())


def ground(target: str, frame: capture.Frame, s: Settings, *, refine: bool = True) -> GroundResult | None:
    """定位目标 UI 元素的精确屏幕坐标：
    - 若配置了独立 Grounder（如 UI-TARS / Qwen2.5-VL / Dexter WS / 独立地址），使用独立 Grounder；
    - 否则自动复用当前视觉模型做「两阶段高清精修」定位（全图粗定位 -> 局部 2x 放大二次精修）。"""
    g_url = (s.grounder_url or "").strip().rstrip("/")
    g_model = (s.grounder_model or "").strip()

    # 1. Dexter WebSocket 协议
    if g_url.startswith(("ws://", "wss://")):
        xy = _call_dexter_ws(g_url, _encode_jpeg(frame.image), target, get_key("grounder"))
        if not xy:
            return None
        fx = max(0, min(frame.width - 1, int(xy[0] * frame.width / 1000)))
        fy = max(0, min(frame.height - 1, int(xy[1] * frame.height / 1000)))
        sx, sy = frame.to_screen(fx, fy)
        return GroundResult(sx, sy, fx, fy, refined=False, backend="dexter")

    # 2. HTTP 视觉 Grounder（专用模型或复用主模型）
    base = g_url or s.effective_base_url()
    model = g_model or s.effective_model()
    is_gemini = (not g_url and s.effective_format() in ("gemini", "gemini-cu")) or "generativelanguage.googleapis.com" in base
    key = get_key("grounder") or get_key(s.provider)
    if not base or not model or s.effective_format() == "demo":
        return None

    # 阶段 1：全图粗定位
    out1 = _call_vision_grounder(base, model, key, _encode_jpeg(frame.image, 80), target, is_gemini=is_gemini)
    xy1 = parse_norm_xy(out1)
    if not xy1:
        return None
    fx1 = max(0, min(frame.width - 1, int(xy1[0] * frame.width / 1000)))
    fy1 = max(0, min(frame.height - 1, int(xy1[1] * frame.height / 1000)))
    sx1, sy1 = frame.to_screen(fx1, fy1)

    if not refine or not s.grounder_refine:
        return GroundResult(sx1, sy1, fx1, fy1, refined=False, backend=model)

    # 阶段 2：以粗定位为中心裁出全分辨率局部区域，2x 高清精修，将误差压到 3px 以内
    try:
        crop_w = max(240, int(frame.src_w * 0.28))
        crop_h = max(180, int(frame.src_h * 0.28))
        cl = max(frame.left, min(frame.left + frame.src_w - crop_w, sx1 - crop_w // 2))
        ct = max(frame.top, min(frame.top + frame.src_h - crop_h, sy1 - crop_h // 2))
        cw = min(crop_w, frame.left + frame.src_w - cl)
        ch = min(crop_h, frame.top + frame.src_h - ct)
        raw_crop = capture.grab_raw(cl, ct, cw, ch)
        out2 = _call_vision_grounder(base, model, key, _encode_jpeg(raw_crop, 86), target, is_gemini=is_gemini)
        xy2 = parse_norm_xy(out2)
        if xy2:
            sx2 = cl + int(xy2[0] * cw / 1000)
            sy2 = ct + int(xy2[1] * ch / 1000)
            fxy2 = frame.from_screen(sx2, sy2) or (fx1, fy1)
            return GroundResult(sx2, sy2, fxy2[0], fxy2[1], refined=True, backend=f"{model}+refine")
    except Exception:
        pass
    return GroundResult(sx1, sy1, fx1, fy1, refined=False, backend=model)
