"""UIA 集成测试：启动一个测试窗口（独立进程），用 uia 模块列元素、写值、按按钮，再读回结果。
    python tests/uia_fixture.py            # 运行测试
"""
import ctypes
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.abspath("."))

if len(sys.argv) > 1 and sys.argv[1] == "--app":
    from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget
    app = QApplication(sys.argv)
    w = QWidget()
    w.setWindowTitle("FreefallFixture")
    lay = QVBoxLayout(w)
    e = QLineEdit()
    e.setAccessibleName("搜索框")
    b = QPushButton("搜索")
    lab = QLabel("等待")
    lab.setAccessibleName("结果")
    b.clicked.connect(lambda: (lab.setText(f"结果：{e.text()}"), lab.setAccessibleName(f"结果：{e.text()}")))
    for x in (e, b, lab):
        lay.addWidget(x)
    w.resize(360, 200)
    w.show()
    app.exec()
    sys.exit(0)

from freefall_win.desktop import uia
from freefall_win.desktop import win32

win32.enable_dpi_awareness()
p = subprocess.Popen([sys.executable, __file__, "--app"])
try:
    hwnd = 0
    for _ in range(100):
        hwnd = ctypes.windll.user32.FindWindowW(None, "FreefallFixture")
        if hwnd:
            break
        time.sleep(0.1)
    assert hwnd, "fixture window not found"
    time.sleep(0.8)
    t0 = time.perf_counter()
    els = uia.elements(hwnd, timeout=5)
    print(f"{len(els)} elements in {(time.perf_counter() - t0) * 1000:.0f}ms:", [(e.id, e.role, e.name) for e in els])
    edit = next(e for e in els if e.role == "edit")
    btn = next(e for e in els if e.role == "button" and e.name == "搜索")
    assert uia.set_value(edit, "Jev 你好"), "set_value failed"
    print("press:", uia.press(btn))
    time.sleep(0.3)
    els2 = uia.elements(hwnd, timeout=5)
    print("after:", [(e.role, e.name, e.value) for e in els2])

    def read_label():
        u = uia._get()
        root = u.auto.ElementFromHandle(hwnd)
        cond = u.auto.CreatePropertyCondition(30003, 50020)  # Text
        found = root.FindAll(4, cond)
        return [found.GetElement(i).CurrentName for i in range(found.Length)]

    labels = uia._get().run(read_label)
    print("labels:", labels)
    assert any("结果：Jev 你好" in x for x in labels), "button press did not take effect"
    # 过期检测：元素已变就拒绝
    try:
        uia.press(uia.Element(9, "button", "不存在", (0, 0, 10, 10), ref=btn.ref))
        print("stale check: FAILED (no error)")
    except uia.StaleTarget:
        print("stale check: ok")
    print("UIA FIXTURE OK")
finally:
    p.kill()
