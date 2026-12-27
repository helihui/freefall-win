"""伴随光标覆盖层：每块屏幕一个透明、鼠标穿透、置顶、且不会被截进截图的窗口。

状态：listening（随声音起伏的光环）、thinking（流光）、working（飞向目标并拖尾）、
paused（琥珀色静止）、error（抖一下）、done（绿色落地后淡出）。
另有引导模式的画笔：指向标签、圆圈、箭头、高亮框。
"""
from __future__ import annotations

import math
import threading
import time

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QGuiApplication, QLinearGradient, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import QWidget

from freefall_win.desktop import win32
from . import theme


class Companion:
    """全局状态（物理像素坐标），所有屏幕的覆盖窗共享。"""

    def __init__(self):
        self.state = "idle"
        self.pos = QPointF(*win32.cursor_pos())
        self.target: QPointF | None = None
        self.label = ""
        self.bubble = ""
        self.bubble_t = 0.0
        self.level = 0.0
        self.trail: list[tuple[QPointF, float]] = []
        self.inks: list[dict] = []
        self.state_t = time.monotonic()
        self.visible = False
        self.fade = 0.0  # 0..1 可见度
        self.hide_at = 0.0
        self.follow_cursor = True
        # 正在操控的桌面应用窗口（物理像素），绘制蓝色呼吸闪动边框
        self.target_hwnd: int = 0
        self.target_rect: tuple[int, int, int, int] | None = None
        self.target_title: str = ""
        self.border_fade: float = 0.0


class OverlayWindow(QWidget):
    def __init__(self, screen, model: Companion):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.m = model
        self.scr = screen
        self.setScreen(screen)
        self.setGeometry(screen.geometry())
        self.mon = self._match_monitor()

    def _match_monitor(self):
        for mon in win32.monitors():
            if mon.name == self.scr.name():
                return mon
        g = self.scr.geometry()
        dpr = self.scr.devicePixelRatio()
        return win32.Monitor(0, self.scr.name(), g.x(), g.y(), int(g.width() * dpr), int(g.height() * dpr), False)

    def showEvent(self, e):
        super().showEvent(e)
        hwnd = int(self.winId())
        win32.set_click_through(hwnd)
        win32.exclude_from_capture(hwnd)

    def local(self, x: float, y: float) -> QPointF:
        dpr = self.scr.devicePixelRatio()
        return QPointF((x - self.mon.left) / dpr, (y - self.mon.top) / dpr)

    def scale(self) -> float:
        return 1 / self.scr.devicePixelRatio()

    # ------------------------------------------------------------ 绘制
    def paintEvent(self, _):
        m = self.m
        if m.fade <= 0.01 and m.border_fade <= 0.01 and not m.inks:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        now = time.monotonic()
        if m.border_fade > 0.01 and m.target_rect is not None:
            self._window_border(p, m.target_rect, now, m.border_fade)
        for ink in m.inks:
            self._ink(p, ink, now)
        if m.fade > 0.01:
            p.setOpacity(m.fade)
            self._companion(p, now)
        p.end()

    def _window_border(self, p: QPainter, rect: tuple[int, int, int, int], now: float, fade: float):
        """在被操控的桌面应用四周绘制蓝色呼吸闪动边框 + 柔和外光晕（等待确认时为琥珀色）。"""
        l, t, w, h = rect
        # 过滤掉不在当前屏幕的窗口
        if l + w <= self.mon.left or l >= self.mon.left + self.mon.width:
            return
        if t + h <= self.mon.top or t >= self.mon.top + self.mon.height:
            return
        p1 = self.local(l, t)
        p2 = self.local(l + w, t + h)
        # Windows 10/11 无阴影窗口通常有约 7px 不可见调整边，略微内收 2px 更贴合可见边框
        box = QRectF(p1, p2).adjusted(2, 2, -2, -2)
        if box.width() < 20 or box.height() < 20:
            return
        pulse = 0.5 + 0.5 * math.sin(now * 5.2)  # 柔和呼吸闪动
        is_paused = self.m.state == "paused"
        base_col = QColor(245, 158, 11) if is_paused else QColor(56, 189, 248)   # 琥珀 / 霓虹青蓝
        deep_col = QColor(251, 191, 36) if is_paused else QColor(37, 99, 235)    # 金黄 / 电光蓝
        p.save()
        p.setBrush(Qt.NoBrush)
        # 3 层外扩柔和呼吸光晕
        for idx, (expand, alpha_base) in enumerate([(8, 35), (5, 70), (2.5, 115)]):
            c = QColor(deep_col if idx == 0 else base_col)
            c.setAlpha(int(alpha_base * (0.45 + 0.55 * pulse) * fade))
            p.setPen(QPen(c, 3.0 - idx * 0.4))
            p.drawRoundedRect(box.adjusted(-expand, -expand, expand, expand), 10 + expand * 0.4, 10 + expand * 0.4)
        # 主呼吸边框（流动渐变蓝）
        grad = QLinearGradient(box.topLeft(), box.bottomRight())
        sh = (now * 0.45) % 1.0
        c_hi = QColor(186, 230, 253) if not is_paused else QColor(254, 243, 199)
        c_hi.setAlpha(int((190 + 65 * pulse) * fade))
        c_main = QColor(base_col)
        c_main.setAlpha(int((165 + 90 * pulse) * fade))
        c_deep = QColor(deep_col)
        c_deep.setAlpha(int((145 + 95 * pulse) * fade))
        grad.setColorAt(0.0, c_main)
        grad.setColorAt(max(0.02, min(0.98, sh)), c_hi)
        grad.setColorAt(1.0, c_deep)
        p.setPen(QPen(QBrush(grad), 2.8 + 0.8 * pulse))
        p.drawRoundedRect(box, 10, 10)
        # 顶部居中精致药丸角标：清晰提示用户正在控制哪个应用（不挡内容、鼠标穿透）
        badge = "⚠ 等待确认" if is_paused else "⚡ Freefall 正在控制"
        f = QFont("Microsoft YaHei UI", 9)
        f.setWeight(QFont.DemiBold)
        p.setFont(f)
        fm = QFontMetrics(f)
        bw = fm.horizontalAdvance(badge) + 20
        bh = 22
        bx = box.center().x() - bw / 2
        by = max(4.0, box.top() - bh / 2)
        brect = QRectF(bx, by, bw, bh)
        bg_c = QColor(15, 23, 42, int(225 * fade))
        bd_c = QColor(base_col)
        bd_c.setAlpha(int((180 + 75 * pulse) * fade))
        p.setPen(QPen(bd_c, 1.3))
        p.setBrush(bg_c)
        p.drawRoundedRect(brect, bh / 2, bh / 2)
        txt_c = QColor(240, 249, 255, int(245 * fade))
        p.setPen(txt_c)
        p.drawText(brect, Qt.AlignCenter, badge)
        p.restore()

    def _colors(self):
        return theme.STATE_COLORS.get(self.m.state, theme.STATE_COLORS["idle"])

    def _companion(self, p: QPainter, now: float):
        m = self.m
        c1, c2 = self._colors()
        pos = self.local(m.pos.x(), m.pos.y())
        k = self.scale() * 1.0
        if m.state == "error":  # 抖一下
            dt = now - m.state_t
            if dt < 0.45:
                pos += QPointF(math.sin(dt * 60) * 6 * (1 - dt / 0.45), 0)
        # 拖尾
        for i, (tp, tt) in enumerate(m.trail):
            age = now - tt
            if age > 0.35:
                continue
            a = (1 - age / 0.35) * 0.55
            lp = self.local(tp.x(), tp.y())
            col = QColor(c1)
            col.setAlphaF(a)
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            r = (3 + 5 * (1 - age / 0.35)) * k * 2
            p.drawEllipse(lp, r, r)
        # 光晕
        glow = QRadialGradient(pos + QPointF(10 * k, 12 * k), 46 * k)
        gc = QColor(c1)
        gc.setAlpha(90)
        glow.setColorAt(0, gc)
        glow.setColorAt(1, QColor(0, 0, 0, 0))
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(glow))
        p.drawEllipse(pos + QPointF(10 * k, 12 * k), 46 * k, 46 * k)
        # 聆听光环
        if m.state == "listening":
            for i in range(3):
                ph = (now * 1.4 + i / 3) % 1.0
                r = (18 + 26 * ph + 30 * m.level) * k * 1.6
                col = QColor(c1)
                col.setAlphaF(max(0.0, 0.7 * (1 - ph)) * (0.4 + m.level))
                p.setPen(QPen(col, 2.2 * k * 1.6))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(pos + QPointF(8 * k, 10 * k), r, r)
        # 本体
        size = 30 * k * 1.6
        if m.state == "thinking":
            size *= 1 + 0.06 * math.sin(now * 7)
        g = QLinearGradient(pos, pos + QPointF(size, size))
        if m.state == "thinking":
            sh = (now * 0.9) % 1.0
            g.setColorAt(0, c1)
            g.setColorAt(max(0.01, min(0.99, sh)), QColor(255, 255, 255))
            g.setColorAt(1, c2)
        else:
            g.setColorAt(0, c1)
            g.setColorAt(1, c2)
        p.save()
        p.translate(pos)
        p.rotate(-8 if m.state != "working" else -14)
        path = theme.pointer_path(size)
        p.setPen(QPen(QColor(255, 255, 255, 235), 2.0 * k * 1.4))
        p.setBrush(g)
        p.drawPath(path)
        if m.state == "done":
            p.setPen(QPen(QColor(255, 255, 255), 2.4 * k * 1.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPolyline([QPointF(size * 0.30, size * 0.40), QPointF(size * 0.40, size * 0.52), QPointF(size * 0.60, size * 0.30)])
        p.restore()
        # 气泡
        text = m.bubble or m.label
        if text:
            self._bubble(p, pos + QPointF(size * 0.9, size * 0.95), text, c1)

    def _bubble(self, p: QPainter, at: QPointF, text: str, accent: QColor):
        f = QFont("Microsoft YaHei UI", 10)
        f.setWeight(QFont.DemiBold)
        p.setFont(f)
        fm = QFontMetrics(f)
        maxw = 380
        rect = fm.boundingRect(0, 0, maxw, 400, Qt.TextWordWrap, text[:300])
        w, h = rect.width() + 24, rect.height() + 14
        x, y = at.x(), at.y()
        if x + w > self.width() - 8:
            x = max(8, at.x() - w - 50)
        if y + h > self.height() - 8:
            y = max(8, at.y() - h - 60)
        box = QRectF(x, y, w, h)
        p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 140), 1.2))
        p.setBrush(QColor(16, 16, 22, 232))
        p.drawRoundedRect(box, 11, 11)
        p.setPen(QColor("#f4f4f5"))
        p.drawText(box.adjusted(12, 7, -12, -7), Qt.TextWordWrap, text[:300])

    def _ink(self, p: QPainter, ink: dict, now: float):
        age = now - ink.get("t", now)
        appear = min(1.0, age / 0.25)
        col = QColor(theme.ACCENT)
        pen = QPen(col, 3.5 * self.scale() * 1.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        kind = ink["kind"]
        if kind == "circle":
            c = self.local(ink["x"], ink["y"])
            r = ink["r"] * self.scale() * appear
            p.drawEllipse(c, r, r)
        elif kind == "highlight":
            a = self.local(ink["x"], ink["y"])
            b = self.local(ink["x"] + ink["w"], ink["y"] + ink["h"])
            fill = QColor(theme.ACCENT)
            fill.setAlpha(int(36 * appear))
            p.setBrush(fill)
            p.drawRoundedRect(QRectF(a, b).adjusted(-4, -4, 4, 4), 8, 8)
        elif kind == "arrow":
            a = self.local(ink["x1"], ink["y1"])
            b0 = self.local(ink["x2"], ink["y2"])
            b = a + (b0 - a) * appear
            p.drawLine(a, b)
            ang = math.atan2(b.y() - a.y(), b.x() - a.x())
            L = 16
            for s in (-0.45, 0.45):
                p.drawLine(b, b - QPointF(math.cos(ang + s) * L, math.sin(ang + s) * L))
        elif kind == "point" and ink.get("label"):
            c = self.local(ink["x"], ink["y"])
            self._bubble(p, c + QPointF(26, 26), ink["label"], theme.ACCENT)


class _Ticker(QObject):
    """动画节拍：用独立线程投递信号（走 posted-event 通道）。
    不用 16ms 的 QTimer：Windows 的 WM_TIMER 优先级最低，某些窗口组合下会被饿死。"""
    timeout = Signal()

    def __init__(self, interval: float = 0.016):
        super().__init__()
        self.interval = interval
        self._on = threading.Event()
        self._pending = False
        threading.Thread(target=self._loop, daemon=True, name="overlay-tick").start()

    def _loop(self):
        while True:
            self._on.wait()
            time.sleep(self.interval)
            if self._on.is_set() and not self._pending:
                self._pending = True
                self.timeout.emit()

    def ack(self):
        self._pending = False

    def isActive(self) -> bool:
        return self._on.is_set()

    def start(self):
        self._on.set()

    def stop(self):
        self._on.clear()


class Overlay:
    """管理所有屏幕的覆盖窗与动画节拍。"""

    def __init__(self):
        self.m = Companion()
        self.windows: list[OverlayWindow] = []
        self.timer = _Ticker()
        self.timer.timeout.connect(self._tick, Qt.QueuedConnection)
        self.last = time.monotonic()
        self.level_fn = lambda: 0.0
        self._build()
        QGuiApplication.instance().screenAdded.connect(lambda *_: self._build())
        QGuiApplication.instance().screenRemoved.connect(lambda *_: self._build())

    def _build(self):
        for w in self.windows:
            w.close()
            w.deleteLater()
        self.windows = [OverlayWindow(s, self.m) for s in QGuiApplication.screens()]
        for w in self.windows:
            w.show()

    # ------------------------------------------------------------ API
    def set_state(self, state: str, text: str | None = None, hold: float = 0.0):
        m = self.m
        if state != m.state:
            m.state_t = time.monotonic()
        m.state = state
        if text is not None:
            m.bubble = text
        if state == "idle":
            m.hide_at = time.monotonic() + max(hold, 0.01)
        else:
            if not m.visible:
                m.pos = QPointF(*win32.cursor_pos()) + QPointF(14, 14)
            m.visible = True
            m.hide_at = time.monotonic() + hold if hold else 0.0
            if state in ("listening", "thinking"):
                m.follow_cursor = True
        self._kick()

    def fly_to(self, x: int, y: int, label: str = ""):
        m = self.m
        m.target = QPointF(x, y)
        m.label = ""
        m.bubble = label
        m.follow_cursor = False
        m.visible = True
        m.hide_at = 0.0
        self._kick()

    def set_target_window(self, hwnd: int, title: str = ""):
        """绑定正在操控的桌面应用窗口，显示蓝色呼吸闪动边框；传 0 则淡出隐藏。"""
        m = self.m
        m.target_hwnd = int(hwnd or 0)
        m.target_title = title
        if m.target_hwnd:
            r = win32.window_rect(m.target_hwnd)
            if r and r[2] > 60 and r[3] > 60:
                m.target_rect = r
        self._kick()

    def ink(self, ink: dict):
        if ink.get("kind") == "clear":
            self.m.inks.clear()
        elif ink.get("kind") == "point":
            self.fly_to(ink["x"], ink["y"], ink.get("label", ""))
            self.m.inks.append({**ink, "t": time.monotonic()})
        elif ink.get("kind") != "none":
            self.m.inks.append({**ink, "t": time.monotonic()})
        self._kick()

    def clear_inks(self):
        self.m.inks.clear()
        self._kick()

    def _kick(self):
        if not self.timer.isActive():
            self.last = time.monotonic()
            self.timer.start()

    # ------------------------------------------------------------ 动画
    def _tick(self):
        self.timer.ack()
        m = self.m
        now = time.monotonic()
        dt = min(0.05, now - self.last)
        self.last = now
        if m.hide_at and now >= m.hide_at:
            m.visible = False
            m.hide_at = 0.0
        m.fade += (1.0 if m.visible else -1.0) * dt * 6
        m.fade = max(0.0, min(1.0, m.fade))
        # 目标应用窗口蓝色呼吸边框实时跟随 + 平滑淡入淡出
        show_border = bool(m.target_hwnd) and m.state in ("thinking", "working", "paused")
        if show_border:
            r = win32.window_rect(m.target_hwnd)
            if r and r[2] > 60 and r[3] > 60:
                m.target_rect = r
            else:
                show_border = False
        m.border_fade += (1.0 if show_border else -1.0) * dt * 5.5
        m.border_fade = max(0.0, min(1.0, m.border_fade))
        if m.border_fade <= 0.01 and not show_border:
            m.target_rect = None
        m.level = self.level_fn() if m.state == "listening" else 0.0
        goal = None
        if m.target is not None and not m.follow_cursor:
            goal = m.target
        elif m.follow_cursor:
            cx, cy = win32.cursor_pos()
            goal = QPointF(cx + 16, cy + 18)
        if goal is not None:
            prev = QPointF(m.pos)
            m.pos += (goal - m.pos) * min(1.0, dt * 16)
            if (m.pos - prev).manhattanLength() > 2 and m.state == "working":
                m.trail.append((QPointF(m.pos), now))
        m.trail = [t for t in m.trail if now - t[1] < 0.4][-40:]
        for w in self.windows:
            w.update()
        if m.fade <= 0 and m.border_fade <= 0 and not m.inks and not m.trail:
            self.timer.stop()
            for w in self.windows:
                w.update()
