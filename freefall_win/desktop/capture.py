"""截屏：mss(GDI BitBlt) 抓取 -> 缩放 -> JPEG。外加“画面稳定门”：动作后等屏幕停止变化再看。"""
from __future__ import annotations

import io
import threading
import time
from dataclasses import dataclass, field

import mss
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from freefall_win.desktop import win32

_local = threading.local()


def _sct() -> "mss.base.MSSBase":
    s = getattr(_local, "sct", None)
    if s is None:
        s = mss.mss()
        _local.sct = s
    return s


@dataclass
class Frame:
    image: Image.Image          # 发给模型的（缩放后）图像
    left: int                   # 对应的屏幕物理像素区域
    top: int
    src_w: int
    src_h: int
    t: float = field(default_factory=time.time)
    capture_ms: float = 0.0
    _jpeg: bytes | None = None

    @property
    def width(self) -> int:
        return self.image.width

    @property
    def height(self) -> int:
        return self.image.height

    def jpeg(self, quality: int = 68) -> bytes:
        if self._jpeg is None:
            buf = io.BytesIO()
            self.image.save(buf, "JPEG", quality=quality, optimize=False)
            self._jpeg = buf.getvalue()
        return self._jpeg

    def to_screen(self, x: float, y: float) -> tuple[int, int]:
        """截图像素 -> 屏幕物理像素（夹在区域内）。"""
        x = min(max(x, 0), self.width - 1)
        y = min(max(y, 0), self.height - 1)
        return (self.left + round((x + 0.5) * self.src_w / self.width - 0.5),
                self.top + round((y + 0.5) * self.src_h / self.height - 0.5))

    def from_screen(self, sx: float, sy: float) -> tuple[int, int] | None:
        lx, ly = sx - self.left, sy - self.top
        if not (0 <= lx < self.src_w and 0 <= ly < self.src_h):
            return None
        return int(lx * self.width / self.src_w), int(ly * self.height / self.src_h)

    def scale(self) -> float:
        return self.src_w / self.width


def grab_raw(left: int, top: int, width: int, height: int) -> Image.Image:
    try:
        shot = _sct().grab({"left": left, "top": top, "width": width, "height": height})
    except mss.exception.ScreenShotError as e:
        _local.sct = None
        raise RuntimeError("无法截屏：屏幕可能已锁定，或当前会话没有可见桌面") from e
    return Image.frombuffer("RGB", shot.size, shot.bgra, "raw", "BGRX", 0, 1)


def capture(monitor: win32.Monitor | None = None, max_edge: int = 1280) -> Frame:
    t0 = time.perf_counter()
    m = monitor or win32.working_monitor()
    img = grab_raw(m.left, m.top, m.width, m.height)
    long_edge = max(img.width, img.height)
    if long_edge > max_edge:
        k = max_edge / long_edge
        size = (max(1, round(img.width * k)), max(1, round(img.height * k)))
        factor = int(1 / k)
        if factor >= 2:  # 先整数倍 reduce（极快），再精修
            img = img.reduce(factor)
        img = img.resize(size, Image.Resampling.BILINEAR)
    f = Frame(img, m.left, m.top, m.width, m.height)
    f.capture_ms = (time.perf_counter() - t0) * 1000
    return f


def crop_zoom(frame: Frame, x: float, y: float, w: float, h: float, max_edge: int = 1024) -> Image.Image:
    """inspect：按截图坐标裁一块，用全分辨率重新抓并放大。"""
    sx, sy = frame.to_screen(x, y)
    ex, ey = frame.to_screen(x + w, y + h)
    sw, sh = max(8, ex - sx), max(8, ey - sy)
    img = grab_raw(sx, sy, sw, sh)
    k = min(4.0, max_edge / max(img.width, img.height))
    if k != 1:
        img = img.resize((max(1, int(img.width * k)), max(1, int(img.height * k))), Image.Resampling.LANCZOS)
    return img


def _thumb(m: win32.Monitor) -> np.ndarray:
    shot = _sct().grab({"left": m.left, "top": m.top, "width": m.width, "height": m.height})
    a = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(shot.height, shot.width, 4)
    return a[::8, ::8, 1].astype(np.int16)  # 1/64 采样的绿色通道，足够判断变化


def wait_settled(monitor: win32.Monitor, max_s: float = 0.45, min_s: float = 0.025, interval: float = 0.025,
                 stop: threading.Event | None = None) -> float:
    """等画面稳定（连续两次几乎无变化），返回等待秒数。网页加载、窗口动画都会被等到。"""
    t0 = time.perf_counter()
    time.sleep(min_s)
    prev = _thumb(monitor)
    calm = 0
    while time.perf_counter() - t0 < max_s:
        if stop is not None and stop.is_set():
            break
        time.sleep(interval)
        cur = _thumb(monitor)
        diff = float(np.mean(np.abs(cur - prev) > 12))
        prev = cur
        calm = calm + 1 if diff < 0.002 else 0
        if calm >= 2:
            break
    return time.perf_counter() - t0


def mask_privacy(frame: Frame, rects: list[tuple[int, int, int, int]]) -> Frame:
    """在截图副本上把隐私黑名单窗口区域涂黑，确保敏感画面绝不发给模型。"""
    if not rects:
        return frame
    img = frame.image.copy()
    draw = ImageDraw.Draw(img)
    masked = False
    for l, t, w, h in rects:
        # 把屏幕物理矩形交集映射到截图像素
        ix1 = max(frame.left, l)
        iy1 = max(frame.top, t)
        ix2 = min(frame.left + frame.src_w, l + w)
        iy2 = min(frame.top + frame.src_h, t + h)
        if ix2 <= ix1 or iy2 <= iy1:
            continue
        x1 = int((ix1 - frame.left) * frame.width / frame.src_w)
        y1 = int((iy1 - frame.top) * frame.height / frame.src_h)
        x2 = int((ix2 - frame.left) * frame.width / frame.src_w)
        y2 = int((iy2 - frame.top) * frame.height / frame.src_h)
        draw.rectangle([x1, y1, x2, y2], fill=(12, 12, 16))
        draw.text((x1 + 12, y1 + 12), "[PRIVACY MASKED]", fill=(120, 120, 130))
        masked = True
    if not masked:
        return frame
    return Frame(img, frame.left, frame.top, frame.src_w, frame.src_h, frame.t, frame.capture_ms)


def grab_patch(cx: int, cy: int, radius: int = 48) -> np.ndarray | None:
    """抓取目标点周围小块灰度像素（<2ms），用于动作后即时验证界面是否真的发生了变化。"""
    try:
        vl, vt, vw, vh = win32.virtual_screen()
        l = max(vl, int(cx) - radius)
        t = max(vt, int(cy) - radius)
        w = min(vl + vw - l, radius * 2)
        h = min(vt + vh - t, radius * 2)
        if w < 16 or h < 16:
            return None
        shot = _sct().grab({"left": l, "top": t, "width": w, "height": h})
        a = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(shot.height, shot.width, 4)
        return a[::2, ::2, 1].astype(np.int16)
    except Exception:
        return None


def patch_changed(before: np.ndarray | None, after: np.ndarray | None, threshold: float = 0.008) -> bool:
    if before is None or after is None or before.shape != after.shape:
        return True  # 无法比对时默认放行，不误报
    return float(np.mean(np.abs(after - before) > 10)) >= threshold


# ---------------------------------------------------------------- Set-of-Mark (SoM) 视觉编号叠图

def annotate_som(frame: Frame, elements: list) -> bytes:
    """在截图副本上把 UIA 元素画成高对比度 #N 标签，返回 JPEG。
    仅用于发给视觉模型，绝不污染原图或用户屏幕。"""
    if not elements:
        return frame.jpeg()
    img = frame.image.copy()
    draw = ImageDraw.Draw(img, "RGBA")
    try:
        font = ImageFont.truetype("arial.ttf", 12)
    except Exception:
        font = ImageFont.load_default()
    palette = [
        (0, 170, 210), (168, 85, 247), (234, 88, 12), (22, 163, 74), (219, 39, 119), (37, 99, 235)
    ]
    used_boxes: list[tuple[int, int, int, int]] = []
    for e in elements[:110]:  # 覆盖优先保留后的核心交互控件
        l, t, w, h = e.rect
        p1 = frame.from_screen(l, t)
        p2 = frame.from_screen(l + w - 1, t + h - 1)
        if p1 is None or p2 is None:
            continue
        x1, y1 = p1
        x2, y2 = max(x1 + 2, p2[0]), max(y1 + 2, p2[1])
        is_focused = bool(getattr(e, "focused", False))
        col = (245, 158, 11) if is_focused else palette[e.id % len(palette)]
        draw.rectangle([x1, y1, x2, y2], outline=(*col, 235 if is_focused else 210), width=2 if is_focused else 1)
        tag = f"#{e.id}"
        tw = len(tag) * 7 + 6
        th = 14
        tx = max(0, min(img.width - tw, x1))
        ty = max(0, y1 - th if y1 >= th else y1)
        # 轻量避让：如果和已画标签严重重叠，略微下移
        for bx1, by1, bx2, by2 in used_boxes[-12:]:
            if tx < bx2 and tx + tw > bx1 and ty < by2 and ty + th > by1:
                ty = min(img.height - th, by2 + 1)
        used_boxes.append((tx, ty, tx + tw, ty + th))
        draw.rectangle([tx, ty, tx + tw, ty + th], fill=(*col, 235))
        draw.text((tx + 3, ty + 1), tag, fill=(255, 255, 255, 255), font=font)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=68, optimize=False)
    return buf.getvalue()


# ---------------------------------------------------------------- 后台持续变化门控截屏流

class ScreenStream:
    """后台轻量级截屏流：按变化门控采集最新帧，调用方 0ms 拿到当前画面。
    Live 实时模式和规划器都可复用。"""

    def __init__(self, max_edge: int = 1280, fps: float = 2.0):
        self.max_edge = max_edge
        self.interval = 1.0 / max(0.2, fps)
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._latest: Frame | None = None
        self._prev_thumb: np.ndarray | None = None
        self._thread: threading.Thread | None = None
        self.on_frame = None  # 可选回调 fn(frame)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="screen-stream")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def latest(self, max_age: float = 1.0) -> Frame | None:
        with self._lock:
            f = self._latest
        if f is not None and time.time() - f.t <= max_age:
            return f
        return None

    def _loop(self) -> None:
        while not self._stop.is_set():
            t0 = time.perf_counter()
            try:
                mon = win32.working_monitor()
                th = _thumb(mon)
                changed = self._prev_thumb is None or self._prev_thumb.shape != th.shape
                if not changed:
                    changed = float(np.mean(np.abs(th - self._prev_thumb) > 14)) > 0.004
                if changed:
                    self._prev_thumb = th
                    f = capture(mon, self.max_edge)
                    with self._lock:
                        self._latest = f
                    if self.on_frame:
                        try:
                            self.on_frame(f)
                        except Exception:
                            pass
            except Exception:
                pass
            dt = time.perf_counter() - t0
            self._stop.wait(max(0.05, self.interval - dt))


# ---------------------------------------------------------------- 96x54 分块 CV 状态变化监测（借鉴 BUADive）

_CV_W, _CV_H = 96, 54
_TILE_COLS, _TILE_ROWS = 8, 6  # 48 tiles (12x9 px each)


def compute_cv_arrays(luma: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """给定 (54, 96) uint8 亮度图，计算快速水平/垂直梯度边缘图。"""
    luma_i = luma.astype(np.int16)
    edges = np.zeros_like(luma_i)
    edges[:, 1:] += np.abs(luma_i[:, 1:] - luma_i[:, :-1])
    edges[1:, :] += np.abs(luma_i[1:, :] - luma_i[:-1, :])
    return luma_i, np.clip(edges >> 1, 0, 255)


def grab_cv_frame(monitor: win32.Monitor | None = None) -> tuple[np.ndarray, np.ndarray] | None:
    """抓取当前显示器并下采样到 96x54 亮度+边缘矩阵（<3ms），用于全局 UI 变化感知。"""
    try:
        mon = monitor or win32.working_monitor()
        shot = _sct().grab({"left": mon.left, "top": mon.top, "width": mon.width, "height": mon.height})
        a = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(shot.height, shot.width, 4)
        ys = np.linspace(0, shot.height - 1, _CV_H, dtype=np.intp)
        xs = np.linspace(0, shot.width - 1, _CV_W, dtype=np.intp)
        sub = a[np.ix_(ys, xs)]
        # Rec.601 integer luma: (77*R + 150*G + 29*B) >> 8
        luma = ((77 * sub[:, :, 2].astype(np.uint16) + 150 * sub[:, :, 1].astype(np.uint16) + 29 * sub[:, :, 0].astype(np.uint16)) >> 8).astype(np.uint8)
        return compute_cv_arrays(luma)
    except Exception:
        return None


def cv_diff(before: tuple[np.ndarray, np.ndarray] | None, after: tuple[np.ndarray, np.ndarray] | None) -> dict:
    """比对两帧 96x54 (luma, edges)，返回 global_mad / edge_mad / changed_tiles / changed。"""
    if before is None or after is None or before[0].shape != after[0].shape:
        return {"global_mad": 0.0, "edge_mad": 0.0, "changed_tiles": 0, "changed": True}
    dl = np.abs(after[0] - before[0])
    de = np.abs(after[1] - before[1])
    global_mad = float(np.mean(dl))
    edge_mad = float(np.mean(de))
    tiles = dl.reshape(_TILE_ROWS, _CV_H // _TILE_ROWS, _TILE_COLS, _CV_W // _TILE_COLS)
    tile_mads = np.mean(tiles, axis=(1, 3))
    changed_tiles = int(np.sum(tile_mads >= 6.0))
    max_tile = float(np.max(tile_mads))
    changed = changed_tiles >= 2 or global_mad >= 3.2 or edge_mad >= 4.0 or max_tile >= 14.0
    return {"global_mad": global_mad, "edge_mad": edge_mad, "changed_tiles": changed_tiles, "changed": changed}
