"""面板（输入框 + 模式 + 步骤列表）与确认胶囊。"""
from __future__ import annotations

import json
import time

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (QButtonGroup, QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMenu, QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from freefall_win.desktop import win32
from freefall_win.core.config import MODES, Settings, data_dir

MODE_LABELS = [("dry-run", "演练"), ("background", "后台"), ("drive", "驾驶"), ("guide", "引导")]
ICONS = {"run": "◌", "ok": "✓", "failed": "✕", "denied": "⊘", "say": "💬", "user": "🎙", "queue": "⏳", "info": "·"}


class Panel(QWidget):
    submitted = Signal(str)
    stop_clicked = Signal()
    mode_changed = Signal(str)
    full_access_toggled = Signal(bool)
    tab_selected = Signal(str)
    app_selected = Signal(int, str, str)
    settings_clicked = Signal()
    guide_clicked = Signal()
    mic_clicked = Signal()
    live_toggled = Signal(bool)

    def __init__(self, settings: Settings):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.s = settings
        self.prev_hwnd = 0
        self._drag_pos: QPoint | None = None
        self._moved_by_user = False
        self.setFixedWidth(380)
        self.setMaximumHeight(560)
        self._expanded = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 14)
        self.card = QFrame(objectName="Panel")
        self._apply_card_style(live=False, expanded=False)
        sh = QGraphicsDropShadowEffect(blurRadius=30, offset=QPoint(0, 8), color=QColor(0, 0, 0, 150))
        self.card.setGraphicsEffect(sh)
        outer.addWidget(self.card)
        lay = QVBoxLayout(self.card)
        lay.setContentsMargins(10, 6, 8, 6)
        lay.setSpacing(0)

        # ---- Skydive 风格极简胶囊输入条（默认只显示这一行，支持自由拖动 + 一键点击麦克风开启 Live）----
        self.pill_bar = QWidget()
        pill_lay = QHBoxLayout(self.pill_bar)
        pill_lay.setContentsMargins(4, 2, 2, 2)
        pill_lay.setSpacing(6)
        self.drag_grip = QLabel("⋮⋮")
        self.drag_grip.setToolTip("按住此处拖动位置")
        self.drag_grip.setCursor(Qt.OpenHandCursor)
        self.drag_grip.setStyleSheet("color: #71717a; font-size: 13px; padding: 0 2px;")
        self.ask = QLineEdit(objectName="Ask", placeholderText="Control computer · 输入或点麦克风")
        self.ask.setStyleSheet("QLineEdit#Ask { background: transparent; border: none; padding: 6px 4px; font-size: 14px; }")
        self.ask.returnPressed.connect(self._submit)
        self.mic = QPushButton("🎙", checkable=True, toolTip="点击一键开启/关闭 Live 实时语音+看屏")
        self.mic.setFixedSize(34, 34)
        self.mic.setStyleSheet(
            "QPushButton { background: rgba(255,255,255,20); border: none; border-radius: 17px; font-size: 15px; padding: 0; }"
            "QPushButton:hover { background: rgba(255,255,255,34); }"
            "QPushButton:checked { background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 #06b6d4, stop:1 #3b82f6); color: #fff; }"
        )
        self.mic.toggled.connect(self.live_toggled)
        self.expand_btn = QPushButton("▾", objectName="Icon", toolTip="展开/收起详细控制面板")
        self.expand_btn.clicked.connect(lambda: self.set_expanded(not self._expanded))
        pill_lay.addWidget(self.drag_grip)
        pill_lay.addWidget(self.ask, 1)
        pill_lay.addWidget(self.mic)
        pill_lay.addWidget(self.expand_btn)
        lay.addWidget(self.pill_bar)

        # ---- 可折叠详细控制抽屉（点击 ▾ 展开）----
        self.drawer = QWidget()
        dlay = QVBoxLayout(self.drawer)
        dlay.setContentsMargins(6, 10, 8, 8)
        dlay.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(5)
        self.title = QLabel("Freefall", objectName="Title")
        self.status = QLabel("", objectName="Muted")
        self.status.setMinimumWidth(10)
        self.status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.live_btn = QPushButton("● Live", checkable=True, toolTip="开启/关闭实时语音+看屏模式（无需按住热键）")
        self.live_btn.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.live_btn.setStyleSheet(
            "QPushButton { padding: 3px 10px; font-size: 12px; border-radius: 10px; }"
            "QPushButton:checked { background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #06b6d4, stop:1 #8b5cf6); border: none; color: #fff; font-weight: 600; }"
        )
        self.live_btn.toggled.connect(self.live_toggled)
        self.perm_btn = QPushButton("🛡 安全", checkable=True, toolTip="切换权限：安全模式（高风险操作需确认） / 允许完全访问（免确认且不拦截）")
        self.perm_btn.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.perm_btn.setStyleSheet(
            "QPushButton { padding: 3px 10px; font-size: 11.5px; border-radius: 10px; color: #a1a1aa; }"
            "QPushButton:checked { background: rgba(239,68,68,215); border: 1px solid #f87171; color: #fff; font-weight: 600; }"
        )
        self.perm_btn.toggled.connect(self.full_access_toggled)
        self.app_btn = QPushButton("🎯", objectName="Icon", checkable=True, toolTip="选择并锁定要控制的桌面 PC 应用（如微信），支持 UIA 读取与操作")
        self.app_btn.setStyleSheet(
            "QPushButton { padding: 3px 7px; border-radius: 9px; }"
            "QPushButton:checked { background: rgba(6,182,212,215); border: 1px solid #22d3ee; color: #fff; }"
        )
        self.app_btn.clicked.connect(self._open_app_menu)
        self.tab_btn = QPushButton("🌐", objectName="Icon", toolTip="选择要控制的浏览器标签页 (Tab)")
        self.tab_btn.clicked.connect(self._open_tab_menu)
        guide = QPushButton("?", objectName="Icon", toolTip="使用引导教程")
        guide.clicked.connect(self.guide_clicked)
        gear = QPushButton("⚙", objectName="Icon", toolTip="设置")
        gear.clicked.connect(self.settings_clicked)
        close = QPushButton("✕", objectName="Icon", toolTip="隐藏面板 (Esc)")
        close.clicked.connect(self.hide)
        head.addWidget(self.title)
        head.addStretch(1)
        head.addWidget(self.perm_btn)
        head.addWidget(self.live_btn)
        head.addWidget(self.app_btn)
        head.addWidget(self.tab_btn)
        head.addWidget(guide)
        head.addWidget(gear)
        head.addWidget(close)
        dlay.addLayout(head)

        meta = QHBoxLayout()
        meta.setSpacing(8)
        self.hint = QLabel("", objectName="Muted")
        meta.addWidget(self.status, 1)
        meta.addWidget(self.hint)
        dlay.addLayout(meta)

        # 下一步意图建议胶囊（最多 3 个，点击立刻执行；也可直接打字或语音选择）
        self.sug_box = QWidget()
        self.sug_lay = QHBoxLayout(self.sug_box)
        self.sug_lay.setContentsMargins(0, 0, 0, 0)
        self.sug_lay.setSpacing(6)
        self.sug_btns: list[QPushButton] = []
        for idx in range(3):
            b = QPushButton("", toolTip="点击立即执行此下一步（或直接说出“选第1个/第2个/第3个”）")
            b.setStyleSheet(
                "QPushButton { background: rgba(34,211,238,24); border: 1px solid rgba(34,211,238,95);"
                " border-radius: 11px; padding: 4px 8px; font-size: 11.5px; color: #cffafe; }"
                "QPushButton:hover { background: rgba(34,211,238,52); }"
            )
            b.clicked.connect(lambda _=False, i=idx: self._pick_suggestion(i))
            b.hide()
            self.sug_lay.addWidget(b)
            self.sug_btns.append(b)
        self.sug_box.hide()
        dlay.addWidget(self.sug_box)

        seg = QFrame(objectName="SegBox")
        sl = QHBoxLayout(seg)
        sl.setContentsMargins(3, 3, 3, 3)
        sl.setSpacing(2)
        self.group = QButtonGroup(self)
        self.mode_buttons = {}
        for key, label in MODE_LABELS:
            b = QPushButton(label, objectName="Seg", checkable=True, toolTip=MODES[key])
            b.clicked.connect(lambda _=False, k=key: self.mode_changed.emit(k))
            self.group.addButton(b)
            sl.addWidget(b)
            self.mode_buttons[key] = b
        dlay.addWidget(seg)

        trow = QHBoxLayout()
        self.task = QLabel("最近的任务", objectName="Task")
        self.task.setWordWrap(True)
        self.task.setMaximumHeight(46)
        self.stop = QPushButton("停止", objectName="Danger")
        self.stop.clicked.connect(self.stop_clicked)
        self.stop.hide()
        trow.addWidget(self.task, 1)
        trow.addWidget(self.stop)
        dlay.addLayout(trow)
        self.steps = QListWidget()
        self.steps.setFixedHeight(200)
        self.steps.setWordWrap(True)
        self.steps.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.steps.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.steps.verticalScrollBar().rangeChanged.connect(lambda _min, _max: self._on_scroll_range(_max))
        self._stick_bottom = True
        dlay.addWidget(self.steps)
        self.timing = QLabel("", objectName="Muted")
        dlay.addWidget(self.timing)

        self.drawer.hide()
        lay.addWidget(self.drawer)

        QShortcut(QKeySequence("Escape"), self, activated=self.hide)
        self.current_suggestions: list[str] = []
        self.apply_settings(settings)
        self.show_history()

    def set_suggestions(self, items: list[str]):
        self.current_suggestions = [x.strip() for x in (items or ()) if x.strip()][:3]
        for i, b in enumerate(self.sug_btns):
            if i < len(self.current_suggestions):
                txt = self.current_suggestions[i]
                b.setText(f"{i + 1}.{txt[:9]}{'…' if len(txt) > 9 else ''}")
                b.setToolTip(f"{txt}\n点击立即执行（或语音说“选第{i + 1}个”）")
                b.show()
            else:
                b.hide()
        self.sug_box.setVisible(bool(self.current_suggestions))
        self.scroll_bottom()

    def _pick_suggestion(self, idx: int):
        if 0 <= idx < len(self.current_suggestions):
            txt = self.current_suggestions[idx]
            self.hide()
            if self.prev_hwnd:
                win32.bring_to_front(self.prev_hwnd)
            QTimer.singleShot(80, lambda: self.submitted.emit(txt))

    # ------------------------------------------------------------
    def _apply_card_style(self, *, live: bool, expanded: bool):
        r = "18px" if expanded else "25px"
        border = "1.5px solid #22d3ee" if live else "1.5px solid rgba(56,189,248,0.82)"
        self.card.setStyleSheet(f"#Panel {{ background: rgba(24,24,30,242); border: {border}; border-radius: {r}; }}")

    def set_expanded(self, expanded: bool):
        self._expanded = bool(expanded)
        self.drawer.setVisible(self._expanded)
        self.expand_btn.setText("▴" if self._expanded else "▾")
        self.setFixedWidth(486 if self._expanded else 380)
        self._apply_card_style(live=self.mic.isChecked(), expanded=self._expanded)
        self.adjustSize()
        self._clamp_to_screen()

    def set_live_state(self, on: bool):
        for btn in (self.live_btn, self.mic):
            btn.blockSignals(True)
            btn.setChecked(on)
            btn.blockSignals(False)
        self.live_btn.setText("● Live 中" if on else "● Live")
        self.live_btn.adjustSize()
        self.live_btn.updateGeometry()
        self.ask.setPlaceholderText("Live 实时聆听中，直接说话…" if on else "Control computer · 输入或点麦克风")
        self._apply_card_style(live=on, expanded=self._expanded)

    def apply_settings(self, s: Settings):
        self.s = s
        for k, b in self.mode_buttons.items():
            b.setChecked(k == s.mode)
        self.perm_btn.blockSignals(True)
        self.perm_btn.setChecked(s.full_access)
        self.perm_btn.setText("⚠ 完全访问" if s.full_access else "🛡 安全")
        self.perm_btn.adjustSize()
        self.perm_btn.updateGeometry()
        self.perm_btn.blockSignals(False)
        hk = s.ptt_hotkey.replace("+", "+").title()
        self.hint.setText(f"{hk} 说话 · Esc×2 急停")
        self.status.setText(f"{s.preset.label}" + (f" · {s.effective_model()}" if s.provider != "demo" else ""))

    def set_locked_app_state(self, hwnd: int, proc: str = "", title: str = ""):
        self._locked_hwnd = hwnd
        self.app_btn.blockSignals(True)
        self.app_btn.setChecked(hwnd > 0)
        self.app_btn.blockSignals(False)
        if hwnd > 0:
            label = (proc or title or "桌面应用").removesuffix(".exe")
            self.app_btn.setToolTip(f"已锁定 PC 应用：{label}（点击切换或取消）")
        else:
            self.app_btn.setToolTip("选择并锁定要控制的桌面 PC 应用（如微信），支持 UIA 读取与操作")

    def _open_app_menu(self):
        import os
        cur_hwnd = getattr(self, "_locked_hwnd", 0)
        self.app_btn.blockSignals(True)
        self.app_btn.setChecked(cur_hwnd > 0)
        self.app_btn.blockSignals(False)
        menu = QMenu(self)
        pick_act = menu.addAction("🎯 准星拾取：点击桌面任意应用窗口即锁定")
        pick_act.triggered.connect(self._start_window_pick)
        menu.addSeparator()
        my_pid = os.getpid()
        wins = win32.list_windows_with_rects(24)
        shown = 0
        for h, proc, title, _r in wins:
            if win32.window_pid(h) == my_pid:
                continue
            label = proc.removesuffix(".exe") if proc else "App"
            short_t = (title or "")[:28]
            prefix = "✓ " if h == cur_hwnd else "   "
            act = menu.addAction(f"{prefix}[{label}] {short_t}")
            act.triggered.connect(lambda _=False, hh=h, pp=proc, tt=title: self.app_selected.emit(hh, pp, tt))
            shown += 1
        if shown == 0:
            empty = menu.addAction("暂无其他可见桌面窗口")
            empty.setEnabled(False)
        if cur_hwnd > 0:
            menu.addSeparator()
            unlock = menu.addAction("✕ 取消锁定（恢复全桌面自由控制）")
            unlock.triggered.connect(lambda: self.app_selected.emit(0, "", ""))
        menu.exec(self.app_btn.mapToGlobal(self.app_btn.rect().bottomLeft()))

    def _start_window_pick(self):
        import ctypes, os
        self.status.setText("🎯 请点击要控制的 PC 应用窗口（按 Esc 取消）…")
        my_pid = os.getpid()
        user32 = ctypes.windll.user32
        # 等待用户先松开菜单点击的左键，再监听下一次左键点击
        state = {"armed": False, "ticks": 0}
        timer = QTimer(self)
        timer.setInterval(25)

        def _poll():
            state["ticks"] += 1
            if state["ticks"] > 600:  # 15s 超时自动退出
                timer.stop()
                self.status.setText("已取消窗口拾取")
                return
            if user32.GetAsyncKeyState(0x1B) & 0x8000:  # Esc
                timer.stop()
                self.status.setText("已取消窗口拾取")
                return
            ldown = bool(user32.GetAsyncKeyState(0x01) & 0x8000)
            if not state["armed"]:
                if not ldown:
                    state["armed"] = True
                return
            if ldown:
                timer.stop()
                pt = QCursor.pos()
                hit = win32.window_from_point(pt.x(), pt.y())
                if hit and win32.window_pid(hit[0]) != my_pid:
                    self.app_selected.emit(hit[0], hit[1], hit[2])
                else:
                    self.status.setText("未选中外部应用窗口，请重试")

        timer.timeout.connect(_poll)
        timer.start()

    def _populate_tab_menu(self, menu: QMenu, tabs: list[dict]):
        menu.clear()
        if not tabs:
            act = menu.addAction("未检测到浏览器 · 点击启动托管浏览器（或加载扩展）")
            act.triggered.connect(lambda: self.tab_selected.emit("__launch__"))
            return
        for t in tabs:
            title = (t.get("title") or t.get("url") or "未命名标签页")[:34]
            src = "扩展" if t.get("source") == "ext" else "CDP"
            prefix = "✓ " if t.get("active") else "   "
            act = menu.addAction(f"{prefix}[{src} #{t['index']}] {title}")
            tid = f"{t.get('source', 'cdp')}:{t.get('id') or t['index']}"
            act.triggered.connect(lambda _=False, q=tid: self.tab_selected.emit(q))
        menu.addSeparator()
        clr = menu.addAction("关闭网页控制蓝色边框")
        clr.triggered.connect(lambda: self.tab_selected.emit("__clear_indicator__"))

    def _open_tab_menu(self):
        from freefall_win.browser.cdp import get_browser
        br = get_browser()
        menu = QMenu(self)
        cached = br.cached_tabs()
        if cached:
            self._populate_tab_menu(menu, cached)
        else:
            loading = menu.addAction("⏳ 正在快速读取标签页…")
            loading.setEnabled(False)
            act = menu.addAction("启动托管浏览器")
            act.triggered.connect(lambda: self.tab_selected.emit("__launch__"))

        def _on_fresh(tabs: list[dict]):
            QTimer.singleShot(0, lambda: self._populate_tab_menu(menu, tabs) if menu.isVisible() else None)

        br.refresh_tabs_async(_on_fresh)
        menu.exec(self.tab_btn.mapToGlobal(self.tab_btn.rect().bottomLeft()))

    def _submit(self):
        t = self.ask.text().strip()
        if t:
            self.ask.clear()
            self.hide()
            if self.prev_hwnd:
                win32.bring_to_front(self.prev_hwnd)
            QTimer.singleShot(120, lambda: self.submitted.emit(t))

    def toggle(self, near_tray: bool = True):
        if self.isVisible():
            self.hide()
            return
        self.popup(near_tray)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag_pos = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
            e.accept()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._drag_pos is not None and (e.buttons() & Qt.LeftButton):
            if self.height() > 560:
                self.resize(self.width(), 540)
            self.move(e.globalPosition().toPoint() - self._drag_pos)
            self._moved_by_user = True
            e.accept()
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag_pos = None
            self._clamp_to_screen()
        super().mouseReleaseEvent(e)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.height() > 560:
            QTimer.singleShot(0, self._clamp_to_screen)

    def _clamp_to_screen(self):
        scr = QGuiApplication.screenAt(self.frameGeometry().center()) or QGuiApplication.primaryScreen()
        g = scr.availableGeometry()
        max_h = min(560, g.height() - 16)
        if self.height() > max_h:
            self.resize(self.width(), max_h)
        x = max(g.left(), min(g.right() - self.width(), self.x()))
        y = max(g.top(), min(g.bottom() - self.height(), self.y()))
        if x != self.x() or y != self.y():
            self.move(x, y)

    def popup(self, near_tray: bool = True):
        fg = win32.foreground_window()
        if fg and fg != int(self.winId()):
            self.prev_hwnd = fg
        self.adjustSize()
        if not self._moved_by_user:
            scr = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
            g = scr.availableGeometry()
            if near_tray:
                x, y = g.right() - self.width() - 8, g.bottom() - self.height() - 8
            else:
                x, y = g.center().x() - self.width() // 2, g.top() + int(g.height() * 0.18)
            self.move(x, y)
        self._clamp_to_screen()
        self.show()
        self.raise_()
        self.activateWindow()
        self.ask.setFocus()
        self.scroll_bottom()
        try:
            from freefall_win.browser.cdp import get_browser
            get_browser().refresh_tabs_async()
        except Exception:
            pass

    # ------------------------------------------------------------ 任务展示
    def start_task(self, text: str, *, continued: bool = False, added: str = ""):
        """更新当前任务标题并追加到连续对话流，绝不清除用户前面说过的内容。"""
        if not getattr(self, "_has_live_log", False):
            self.steps.clear()
            self._has_live_log = True
        self.task.setText(text)
        self.stop.show()
        if continued and added:
            self.add_line(f"补充：{added}", "user")
        else:
            self.add_line(added or text, "user")
        # 仅保留最近 80 条记录，防止无限增长
        while self.steps.count() > 80:
            self.steps.takeItem(0)

    def _on_scroll_range(self, maximum: int):
        if self._stick_bottom:
            self.steps.verticalScrollBar().setValue(maximum)

    def scroll_bottom(self):
        self._stick_bottom = True
        sb = self.steps.verticalScrollBar()
        sb.setValue(sb.maximum())
        self.steps.scrollToBottom()
        QTimer.singleShot(0, lambda: (
            self.steps.verticalScrollBar().setValue(self.steps.verticalScrollBar().maximum()),
            self.steps.scrollToBottom(),
        ))

    def add_line(self, text: str, status: str = "info") -> QListWidgetItem:
        it = QListWidgetItem(f"{ICONS.get(status, '·')}  {text}")
        color = {"ok": "#86efac", "failed": "#fca5a5", "denied": "#fcd34d", "say": "#a5f3fc",
                 "user": "#c4b5fd", "queue": "#93c5fd", "run": "#e4e4e7"}.get(status, "#a1a1aa")
        it.setForeground(QColor(color))
        self.steps.addItem(it)
        self.scroll_bottom()
        return it

    def step(self, data: dict):
        st = data.get("status", "run")
        text = data.get("text", "")
        last = self.steps.item(self.steps.count() - 1) if self.steps.count() else None
        if last is not None and last.data(Qt.UserRole) == data.get("raw") and st != "run":
            reason = data.get("reason")
            last.setText(f"{ICONS.get(st, '·')}  {text}" + (f"（{reason}）" if reason else ""))
            last.setForeground(QColor({"ok": "#86efac", "failed": "#fca5a5", "denied": "#fcd34d"}.get(st, "#e4e4e7")))
            self.scroll_bottom()
            return
        it = self.add_line(text + (f"（{data['reason']}）" if data.get("reason") else ""), st)
        it.setData(Qt.UserRole, data.get("raw"))

    def finish(self, ok: bool, summary: str):
        self.stop.hide()
        if summary:
            self.add_line(summary, "ok" if ok else "failed")

    def show_history(self):
        self.steps.clear()
        f = data_dir() / "history.jsonl"
        if not f.exists():
            self.add_line("还没有任务。试试说：“打开记事本写一首关于秋天的诗”")
            return
        try:
            rows = [json.loads(x) for x in f.read_text("utf-8").splitlines()[-8:]]
        except Exception:
            rows = []
        for r in reversed(rows):
            ts = time.strftime("%m-%d %H:%M", time.localtime(r.get("t", 0)))
            self.add_line(f"{ts}  {r.get('task', '')} — {r.get('summary', '')[:40]}", "ok" if r.get("ok") else "failed")


class ConfirmPill(QWidget):
    """“按下「发送」？ 30 秒” —— 允许 / 取消。点击不抢焦点。"""
    answered = Signal(bool)

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)
        card = QFrame(objectName="Panel")
        card.setStyleSheet("#Panel { border: 1px solid #f59e0b; }")
        outer.addWidget(card)
        lay = QHBoxLayout(card)
        lay.setContentsMargins(14, 10, 10, 10)
        self.text = QLabel()
        self.text.setStyleSheet("font-size: 13px; font-weight: 600;")
        self.count = QLabel(objectName="Muted")
        no = QPushButton("取消")
        yes = QPushButton("允许", objectName="Primary")
        no.clicked.connect(lambda: self._answer(False))
        yes.clicked.connect(lambda: self._answer(True))
        lay.addWidget(QLabel("⚠"))
        lay.addWidget(self.text, 1)
        lay.addWidget(self.count)
        lay.addWidget(no)
        lay.addWidget(yes)
        self.timer = QTimer(self, interval=1000, timeout=self._tick)
        self.left = 0

    def showEvent(self, e):
        super().showEvent(e)
        win32.set_no_activate(int(self.winId()))
        win32.exclude_from_capture(int(self.winId()))

    def ask(self, desc: str, reason: str, seconds: int = 30):
        self.text.setText(f"{desc}？  <span style='color:#a1a1aa;font-weight:400'>{reason}</span>")
        self.left = seconds
        self.count.setText(f"{self.left}s")
        self.adjustSize()
        scr = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        g = scr.availableGeometry()
        self.move(g.center().x() - self.width() // 2, g.top() + 40)
        self.show()
        self.raise_()
        self.timer.start()

    def _tick(self):
        self.left -= 1
        self.count.setText(f"{self.left}s")
        if self.left <= 0:
            self._answer(False)

    def _answer(self, ok: bool):
        if not self.isVisible():
            return
        self.timer.stop()
        self.hide()
        self.answered.emit(ok)


class AskPill(QWidget):
    """ask 主动澄清悬浮卡片：展示问题、快捷选项按钮与自由输入。"""
    answered = Signal(object)  # str | None

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)
        card = QFrame(objectName="Panel")
        card.setStyleSheet("#Panel { border: 1.5px solid #f59e0b; border-radius: 16px; }")
        outer.addWidget(card)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(8)
        self.q_lbl = QLabel(wordWrap=True)
        self.q_lbl.setStyleSheet("font-size: 13.5px; font-weight: 600; color: #fef3c7;")
        lay.addWidget(self.q_lbl)
        self.opt_row = QHBoxLayout()
        self.opt_row.setSpacing(6)
        lay.addLayout(self.opt_row)
        inp_row = QHBoxLayout()
        self.input = QLineEdit(objectName="Ask", placeholderText="或直接输入你的补充说明，按 Enter 继续…")
        self.input.returnPressed.connect(lambda: self._done(self.input.text().strip() or None))
        cancel = QPushButton("取消")
        cancel.clicked.connect(lambda: self._done(None))
        inp_row.addWidget(self.input, 1)
        inp_row.addWidget(cancel)
        lay.addLayout(inp_row)

    def showEvent(self, e):
        super().showEvent(e)
        win32.exclude_from_capture(int(self.winId()))

    def ask_question(self, question: str, options: list[str]):
        self.q_lbl.setText(f"⏸ {question}")
        self.input.clear()
        while self.opt_row.count():
            it = self.opt_row.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        for opt in (options or [])[:4]:
            b = QPushButton(opt, objectName="Primary")
            b.clicked.connect(lambda _=False, val=opt: self._done(val))
            self.opt_row.addWidget(b)
        self.setMinimumWidth(420)
        self.adjustSize()
        scr = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        g = scr.availableGeometry()
        self.move(g.center().x() - self.width() // 2, g.top() + 44)
        self.show()
        self.raise_()
        self.activateWindow()
        self.input.setFocus()

    def _done(self, ans: str | None):
        if not self.isVisible():
            return
        self.hide()
        self.answered.emit(ans)
