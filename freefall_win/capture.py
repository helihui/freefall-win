"""截屏：mss(GDI BitBlt) 抓取 -> 缩放 -> JPEG。外加“画面稳定门”：动作后等屏幕停止变化再看。"""
from __future__ import annotations

import io
import threading
import time
from dataclasses import dataclass, field

import mss
import numpy as np
from PIL import Image

from . import win32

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

    def jpeg(self, quality: int = 78) -> bytes:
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


def wait_settled(monitor: win32.Monitor, max_s: float = 1.5, min_s: float = 0.08, interval: float = 0.05,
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
