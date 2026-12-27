"""应用主控：托盘 + 面板 + 覆盖层 + 全局热键 + 语音 + 大脑，全部连起来。"""
from __future__ import annotations

import ctypes
import sys
import threading
import time

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from freefall_win.desktop import executor
from freefall_win.agent import intent_fast
from freefall_win.desktop import uia
from freefall_win.desktop import win32
from .. import APP_NAME
from freefall_win.agent.loop import Agent
from freefall_win.core.config import MODES, Settings
from freefall_win.desktop.hooks import Hooks
from freefall_win.voice.live import make_live
from freefall_win.voice.audio import Recorder, Speaker, STTError, transcribe
from . import theme
from .overlay import Overlay
from .onboarding_dialog import OnboardingDialog
from .panel import AskPill, ConfirmPill, Panel
from .settings_dialog import SettingsDialog


class Bridge(QObject):
    """跨线程信号（钩子线程、大脑线程 -> Qt 主线程）。"""
    event = Signal(str, dict)
    ptt_down = Signal()
    ptt_up = Signal()
    bar = Signal()
    kill = Signal()
    escape = Signal()
    confirm_req = Signal(str, str)
    ask_req = Signal(str, object)
    transcript = Signal(str, str)  # text, error


class FreefallApp:
    def __init__(self, app: QApplication):
        self.app = app
        self.s = Settings.load()
        self.b = Bridge()
        self.overlay = Overlay()
        self.recorder = Recorder(self.s.mic_device)
        self.live_session = None
        self.overlay.level_fn = lambda: (self.live_session.level if (self.live_session and self.live_session.active) else self.recorder.level)
        self.speaker = Speaker()
        self.speaker.enabled = self.s.tts
        self.speaker.voice_pref = self.s.tts_voice
        self.panel = Panel(self.s)
        self.pill = ConfirmPill()
        self.ask_pill = AskPill()
        self.agent = Agent(self.s, self.b.event.emit, self._confirm_blocking, self._ask_blocking)
        self._confirm_ev = threading.Event()
        self._confirm_ok = False
        self._ask_ev = threading.Event()
        self._ask_val: str | None = None
        self.ptt_pointer: tuple[int, int] | None = None
        self.ptt_t = 0.0
        self.idle_clear = QTimer(singleShot=True, interval=25000, timeout=self.overlay.clear_inks)

        # 信号连接
        self.b.event.connect(self._on_event)
        self.b.ptt_down.connect(self._ptt_down)
        self.b.ptt_up.connect(self._ptt_up)
        self.b.bar.connect(lambda: self.panel.toggle(near_tray=False))
        self.b.kill.connect(self._kill)
        self.b.escape.connect(self.speaker.stop)
        self.b.confirm_req.connect(self.pill.ask)
        self.b.ask_req.connect(self.ask_pill.ask_question)
        self.b.transcript.connect(self._on_transcript)
        self.pill.answered.connect(self._confirm_answer)
        self.ask_pill.answered.connect(self._ask_answer)
        self.panel.submitted.connect(self.submit)
        self.panel.stop_clicked.connect(lambda: self.agent.cancel("已停止"))
        self.panel.mode_changed.connect(self.set_mode)
        self.panel.full_access_toggled.connect(self.set_full_access)
        self.panel.tab_selected.connect(self.select_browser_tab)
        self.panel.app_selected.connect(self.select_desktop_app)
        self.panel.settings_clicked.connect(self.open_settings)
        self.panel.guide_clicked.connect(self.open_onboarding)
        self.panel.mic_clicked.connect(lambda: self.overlay.set_state("listening", f"按住 {self.s.ptt_hotkey} 说话", hold=2.5))
        self.panel.live_toggled.connect(self.toggle_live)

        self.hooks = Hooks(self.s.ptt_hotkey, self.s.bar_hotkey,
                           on_ptt_down=self.b.ptt_down.emit, on_ptt_up=self.b.ptt_up.emit,
                           on_bar=self.b.bar.emit, on_kill=self.b.kill.emit,
                           on_user_input=self.agent.user_input, on_escape=self.b.escape.emit)
        self.hooks.start()

        self._tray()
        threading.Thread(target=self._warm, daemon=True).start()
        if not self.s.onboarding_seen:
            QTimer.singleShot(300, self.open_onboarding)
        elif not self.s.disclosure_accepted:
            QTimer.singleShot(300, self.open_settings)
        else:
            self.overlay.set_state("done", f"Freefall 已就绪 · 按住 {self.s.ptt_hotkey} 说话", hold=2.8)

    def _warm(self):
        from freefall_win.browser.bridge import get_bridge
        get_bridge().ensure_started()
        uia.warmup()
        executor.start_apps()

    # ------------------------------------------------------------ 托盘
    def _tray(self):
        self.tray = QSystemTrayIcon(theme.app_icon(), self.app)
        self.tray.setToolTip(f"{APP_NAME} — 说话，它就动手")
        menu = QMenu()
        menu.addAction("打开面板", lambda: self.panel.popup(True))
        self.live_action = QAction("Live 实时语音+看屏模式", menu, checkable=True)
        self.live_action.toggled.connect(self.toggle_live)
        menu.addAction(self.live_action)
        mm = menu.addMenu("模式")
        self.mode_group = QActionGroup(mm)
        self.mode_actions = {}
        for k, lbl in MODES.items():
            a = QAction(lbl, mm, checkable=True, checked=k == self.s.mode)
            a.triggered.connect(lambda _=False, key=k: self.set_mode(key))
            self.mode_group.addAction(a)
            mm.addAction(a)
            self.mode_actions[k] = a
        menu.addAction("使用引导教程…", self.open_onboarding)
        menu.addAction("设置…", self.open_settings)
        menu.addAction("停止当前任务", lambda: self.agent.cancel("已停止"))
        menu.addSeparator()
        menu.addAction("退出", self.quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda r: self.panel.toggle(True) if r == QSystemTrayIcon.Trigger else None)
        self.tray.show()
        self._menu = menu

    def set_mode(self, mode: str):
        if self.agent.busy:
            self.overlay.set_state("error", "任务进行中，结束后再切换模式", hold=2)
            self.panel.apply_settings(self.s)
            return
        self.s.mode = mode
        self.s.save()
        self.agent.reload(self.s)
        self.panel.apply_settings(self.s)
        for k, a in self.mode_actions.items():
            a.setChecked(k == mode)

    def select_browser_tab(self, target: str):
        def _run():
            from freefall_win.browser.cdp import get_browser
            br = get_browser()
            try:
                if target == "__clear_indicator__":
                    br.set_control_indicator(False)
                    self.b.event.emit("status", {"text": "已关闭网页控制蓝色边框"})
                    return
                if target == "__launch__":
                    snap = br.open_url("https://www.baidu.com")
                    br.set_control_indicator(True, "freefall-win 正在控制...")
                else:
                    snap = br.select_tab(target)
                title = (snap.get("title") or snap.get("url") or "当前标签页")[:28]
                self.b.event.emit("status", {"text": f"🌐 已锁定标签页：{title}"})
                # 异步补齐完整页面快照给 AI，不阻塞前端切换反馈
                def _fill_state():
                    try:
                        full_snap = br.snapshot()
                        self.agent._web_state = self.agent._fmt_web(full_snap, br.tabs(use_cache=True))
                    except Exception:
                        pass
                threading.Thread(target=_fill_state, daemon=True).start()
            except Exception as e:
                self.b.event.emit("status", {"text": f"标签页切换失败：{e}"})
        threading.Thread(target=_run, daemon=True).start()

    def select_desktop_app(self, hwnd: int, proc: str, title: str):
        self.agent.set_locked_app(hwnd, proc, title)
        self.panel.set_locked_app_state(hwnd, proc, title)
        if hwnd > 0:
            win32.bring_to_front(hwnd)
            label = (proc or title or "桌面应用").removesuffix(".exe")
            short_t = (title or "")[:24]
            self.b.event.emit("status", {"text": f"🎯 已锁定 PC 应用：{label}" + (f" · {short_t}" if short_t else "")})
        else:
            self.b.event.emit("status", {"text": "已取消桌面应用锁定（恢复全桌面自由控制）"})

    def set_full_access(self, on: bool):
        self.s.full_access = bool(on)
        self.s.save()
        self.agent.reload(self.s)
        self.panel.apply_settings(self.s)
        self.overlay.set_state(
            "paused" if on else "done",
            "⚠ 已开启完全访问（跳过高风险确认，请注意数据安全）" if on else "🛡 已切换回安全确认模式",
            hold=2.5,
        )

    def open_onboarding(self):
        dlg = OnboardingDialog(self.s)
        want_cfg = [False]
        dlg.open_settings_requested.connect(lambda: want_cfg.__setitem__(0, True))
        dlg.finished.connect(lambda _r: self._on_onboarding_done(want_cfg[0]))
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        self._guide_dlg = dlg

    def _on_onboarding_done(self, open_cfg: bool):
        if not self.s.onboarding_seen:
            self.s.onboarding_seen = True
            self.s.save()
        if open_cfg or not self.s.disclosure_accepted:
            self.open_settings()
        else:
            self.overlay.set_state("done", f"Freefall 已就绪 · 按住 {self.s.ptt_hotkey} 说话", hold=2.8)

    def open_settings(self):
        dlg = SettingsDialog(self.s)
        dlg.saved.connect(self._apply_settings)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        self._dlg = dlg

    def _apply_settings(self, s: Settings):
        self.s = s
        self.agent.reload(s)
        self.panel.apply_settings(s)
        self.hooks.set_hotkeys(s.ptt_hotkey, s.bar_hotkey)
        self.speaker.enabled = s.tts
        self.speaker.voice_pref = s.tts_voice
        self.recorder.device_name = s.mic_device
        for k, a in self.mode_actions.items():
            a.setChecked(k == s.mode)
        self.overlay.set_state("done", f"设置已保存 · {s.preset.label}", hold=2)

    def toggle_live(self, on: bool):
        if on:
            if self.live_session and self.live_session.active:
                return
            self.live_session = make_live(self.s, self.agent, lambda txt: self.b.transcript.emit(txt, ""), speaker=self.speaker)
            self.live_session.start()
            self.panel.set_live_state(True)
            self.live_action.blockSignals(True)
            self.live_action.setChecked(True)
            self.live_action.blockSignals(False)
        else:
            if self.live_session:
                self.live_session.stop()
                self.live_session = None
            self.panel.set_live_state(False)
            self.live_action.blockSignals(True)
            self.live_action.setChecked(False)
            self.live_action.blockSignals(False)
            if not self.agent.busy:
                self.overlay.set_state("idle")

    def quit(self):
        self.toggle_live(False)
        self.agent.cancel("退出")
        self.hooks.stop()
        self.tray.hide()
        self.app.quit()

    # ------------------------------------------------------------ 语音
    def _ptt_down(self):
        self.speaker.stop()
        if self.agent.busy:
            self.agent.cancel("你按下了说话键，已停止当前任务")
        self.ptt_pointer = win32.cursor_pos()
        self.ptt_t = time.monotonic()
        if not self.recorder.start(self.s.mic_device):
            self.overlay.set_state("error", self.recorder.error, hold=3)
            return
        self.overlay.clear_inks()
        self.overlay.set_state("listening", "正在听…")
        self.agent.prefetch()

    def _ptt_up(self):
        pcm = self.recorder.stop()
        if time.monotonic() - self.ptt_t < 0.3:
            self.overlay.set_state("idle")
            return
        self.overlay.set_state("thinking", "识别中…")
        self.agent.prefetch()  # 与语音识别并发刷新一帧最新屏幕与连接池
        s = self.s

        def run():
            try:
                text = transcribe(pcm, s)
                self.b.transcript.emit(text, "")
            except STTError as e:
                self.b.transcript.emit("", str(e))
            except Exception as e:  # noqa: BLE001
                self.b.transcript.emit("", f"语音识别出错：{e}")

        threading.Thread(target=run, daemon=True).start()

    def _on_transcript(self, text: str, err: str):
        if err:
            self.overlay.set_state("error", err, hold=4)
            return
        if not text:
            self.overlay.set_state("paused", "没听清，再说一次？", hold=1.5)
            return
        if self.ask_pill.isVisible():
            self.ask_pill._done(text)
            return
        # 支持语音直接选择面板上给出的 3 个下一步选项（如“选第一个 / 第二个”）
        idx = intent_fast.parse_choice_index(text)
        if idx is not None and 0 <= idx < len(self.panel.current_suggestions):
            text = self.panel.current_suggestions[idx]
        self.submit(text, self.ptt_pointer)

    def submit(self, text: str, pointer=None):
        self.idle_clear.stop()
        self.overlay.clear_inks()
        self.overlay.set_state("thinking", f"“{text}”")
        self.agent.submit(text, pointer, interrupt=True)

    def _kill(self):
        self.speaker.stop()
        if self.live_session and self.live_session.active:
            self.toggle_live(False)
        if self.pill.isVisible():
            self.pill._answer(False)
        if self.agent.busy:
            self.agent.cancel("Esc×2：已全部停止")
        else:
            self.overlay.set_state("idle")

    # ------------------------------------------------------------ 确认
    def _confirm_blocking(self, desc: str, reason: str) -> bool:
        """大脑线程里调用，阻塞等待你点“允许/取消”。"""
        self._confirm_ev.clear()
        self._confirm_ok = False
        self.b.confirm_req.emit(desc, reason)
        while not self._confirm_ev.wait(0.1):
            if self.agent.stop.is_set():
                return False
        return self._confirm_ok

    def _confirm_answer(self, ok: bool):
        self._confirm_ok = ok
        self._confirm_ev.set()

    def _ask_blocking(self, question: str, options: list[str]) -> str | None:
        self._ask_ev.clear()
        self._ask_val = None
        self.b.ask_req.emit(question, options)
        while not self._ask_ev.wait(0.1):
            if self.agent.stop.is_set():
                return None
        return self._ask_val

    def _ask_answer(self, ans):
        self._ask_val = ans
        self._ask_ev.set()

    # ------------------------------------------------------------ 大脑事件
    def _on_event(self, kind: str, d: dict):
        ov, panel = self.overlay, self.panel
        if kind == "task":
            panel.start_task(d["text"], continued=d.get("continued", False), added=d.get("added", ""))
        elif kind == "queued":
            panel.add_line(f"已排队 (#{d.get('pos', 1)})：{d['text']}", "queue")
            ov.set_state("working", f"已排队：{d['text'][:16]}")
        elif kind == "state":
            ov.set_state(d["state"], d.get("text"))
        elif kind == "target":
            ov.fly_to(d["x"], d["y"], d.get("label", ""))
        elif kind == "window":
            ov.set_target_window(d.get("hwnd", 0), d.get("title", ""))
        elif kind == "step":
            panel.step(d)
        elif kind == "say":
            ov.set_state(ov.m.state if ov.m.state != "idle" else "working", d["text"])
            panel.add_line(d["text"], "say")
            self.speaker.say(d["text"])
        elif kind == "ink":
            ov.ink(d)
        elif kind == "timing":
            panel.timing.setText(f"第 {d['turn']} 轮 · 首条命令 {d['first_line_ms']:.0f}ms · 本轮 {d['turn_ms']:.0f}ms"
                                 f" · 元素 {d['elements']}")
        elif kind == "done":
            ov.set_target_window(0)
            ov.set_state("done", d["text"], hold=3.0)
            panel.add_line(d["text"], "ok")
        elif kind == "error":
            ov.set_target_window(0)
            ov.set_state("error", d["text"], hold=5.0)
            panel.add_line(d["text"], "failed")
        elif kind == "stopped":
            ov.set_target_window(0)
            ov.set_state("paused", d.get("reason", "已停止"), hold=2.5)
            if self.pill.isVisible():
                self.pill._answer(False)
        elif kind == "idle":
            ov.set_target_window(0)
            panel.finish(d.get("ok", False), "")
            if ov.m.state not in ("done", "error", "paused"):
                ov.set_state("idle")
            elif ov.m.hide_at == 0:
                ov.set_state(ov.m.state, None, hold=3)
            self.idle_clear.start()
        elif kind == "suggestions":
            items = d.get("items") or []
            panel.set_suggestions(items)
            if items and self.live_session and self.live_session.active:
                hint = " ｜ ".join(f"{i+1}.{x[:10]}" for i, x in enumerate(items[:3]))
                ov.set_state("done", f"下一步：{hint}", hold=5.0)


def main() -> int:
    win32.enable_dpi_awareness()
    # 单实例
    ctypes.windll.kernel32.CreateMutexW(None, False, "FreefallWin.SingleInstance")
    if ctypes.windll.kernel32.GetLastError() == 183:
        return 0
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setQuitOnLastWindowClosed(False)
    app.setStyleSheet(theme.QSS)
    app.setWindowIcon(theme.app_icon())
    ff = FreefallApp(app)  # noqa: F841
    return app.exec()
