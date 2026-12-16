"""GUI 冒烟测试：构建全部窗口，模拟一轮事件，把面板/胶囊/覆盖层/设置窗截图保存，然后退出。

    python tests/gui_smoke.py <输出目录>
"""
import os
import sys

sys.path.insert(0, os.path.abspath("."))
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from freefall_win.ui import theme
from freefall_win.ui.app import FreefallApp

app = QApplication(sys.argv)
app.setStyleSheet(theme.QSS)
app.setQuitOnLastWindowClosed(False)
ff = FreefallApp(app)
out = sys.argv[1] if len(sys.argv) > 1 else "."
ticks = [0]
ff.overlay.timer.timeout.connect(lambda: ticks.__setitem__(0, ticks[0] + 1))


def step1():
    ff.panel.popup(True)
    ff.panel.start_task("打开记事本写一首诗")
    ff._on_event("step", {"text": "打开「记事本」", "raw": 'open "notepad"', "status": "run"})
    ff._on_event("step", {"text": "打开「记事本」", "raw": 'open "notepad"', "status": "ok"})
    ff._on_event("say", {"text": "好的，马上写"})
    ff._on_event("step", {"text": "按下「发送」", "raw": "press #3", "status": "denied", "reason": "你取消了"})
    ff._on_event("timing", {"turn": 1, "first_line_ms": 820, "turn_ms": 1900, "elements": 42})
    ff._on_event("state", {"state": "working", "text": "点击"})
    mon = ff.overlay.windows[0].mon
    ff._on_event("target", {"x": mon.left + 500, "y": mon.top + 360, "label": "点击「搜索」"})
    ff._on_event("ink", {"kind": "circle", "x": mon.left + 800, "y": mon.top + 500, "r": 60})
    ff._on_event("ink", {"kind": "arrow", "x1": mon.left + 1000, "y1": mon.top + 700, "x2": mon.left + 840, "y2": mon.top + 540})
    ff.pill.ask("按下「发送」", "目标是「发送」", 30)


def step2():
    m = ff.overlay.m
    print("overlay ticks", ticks[0], "fade", round(m.fade, 2), "state", m.state)
    ff.panel.grab().save(os.path.join(out, "panel.png"))
    ff.pill.grab().save(os.path.join(out, "pill.png"))
    for i, w in enumerate(ff.overlay.windows):
        w.grab().save(os.path.join(out, f"overlay{i}.png"))
    ff.open_settings()


def step3():
    ff._dlg.grab().save(os.path.join(out, "settings.png"))
    ff._on_event("done", {"text": "完成"})
    ff._on_event("idle", {"ok": True, "summary": "完成"})
    ff._on_event("suggestions", {"items": ["立即发送给 AI", "润色刚才的提示词", "清空输入框重来"]})
    ff.panel.grab().save(os.path.join(out, "panel_sug.png"))
    print("smoke ok")
    ff.quit()


QTimer.singleShot(800, step1)
QTimer.singleShot(1800, step2)
QTimer.singleShot(2800, step3)
QTimer.singleShot(10000, app.quit)
app.exec()
