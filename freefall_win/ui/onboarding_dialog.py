"""首次使用引导教程弹窗：4 步快速掌握 Freefall 核心配置与操作。"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QLabel, QPushButton,
                               QStackedWidget, QVBoxLayout, QWidget)

from freefall_win.core.config import Settings


_STEPS: list[tuple[str, str, str]] = [
    (
        "1 / 4 · 欢迎使用 Freefall",
        "说话，它就帮你操作电脑",
        "<p style='line-height:1.65; color:#d4d4d8;'>"
        "Freefall 是你的 Windows 桌面与网页语音智能体。只需说话或打字，它就能看懂屏幕并自动完成点击、输入与网页浏览。</p>"
        "<div style='background:rgba(255,255,255,0.04); border:1px solid rgba(255,255,255,0.08); border-radius:10px; padding:12px;'>"
        "<b>四种运行模式（面板中部可随时切换）：</b><br><br>"
        "• <b>驾驶（默认推荐）</b>：真实鼠标与键盘高速操作电脑，本地应用与浏览器均适用。<br>"
        "• <b>后台</b>：优先通过无障碍接口操作，像素操作后指针归位。<br>"
        "• <b>演练</b>：只规划并显示步骤，不会真实点击，适合先试效果。<br>"
        "• <b>引导</b>：只讲解、画圈和箭头提示，由你自己点击。"
        "</div>",
    ),
    (
        "2 / 4 · 配置 AI 模型与小米 MiMo 语音",
        "30 秒填入 API Key 即可开用",
        "<p style='line-height:1.65; color:#d4d4d8;'>"
        "首次使用建议先在「⚙ 设置」中完成两项基础配置（所有 Key 均安全保存在 Windows 凭据管理器）：</p>"
        "<div style='background:rgba(255,255,255,0.04); border:1px solid rgba(255,255,255,0.08); border-radius:10px; padding:12px;'>"
        "<b>① 模型标签页</b>：选择提供方（OpenAI / Muse / Gemini / 通义千问 / 自定义 API 等）并填入支持视觉的 API Key；"
        "若暂无 Key，可选「演示（无需 Key）」体验。<br><br>"
        "<b>② 语音标签页</b>：已默认预置 <b>小米 MiMo ASR</b>（<code>mimo-v2.5-asr</code>），只需填入识别 Key 即可体验极速中文识别：<br>"
        "获取小米 MiMo 密钥：<a href='https://mimo.mi.com/platform/console/api-keys' "
        "style='color:#38bdf8;'>https://mimo.mi.com/platform/console/api-keys</a><br>"
        "<span style='color:#a1a1aa;'>提示：也可在语音页一键下载「离线 SenseVoice」，断网也能毫秒级识别。</span>"
        "</div>",
    ),
    (
        "3 / 4 · 三种高效指令方式",
        "按住说话 · Live 免热键 · 快捷打字",
        "<div style='background:rgba(255,255,255,0.04); border:1px solid rgba(255,255,255,0.08); border-radius:10px; padding:12px; line-height:1.7;'>"
        "🎙 <b>按住热键说话</b>：按住 <code>Ctrl+Win</code> 说出指令，松开即执行（已拦截 Win 键，不会弹出开始菜单）。<br><br>"
        "🟣 <b>● Live 实时模式</b>：点击面板顶部 <code>● Live</code>，无需按键开口即说；支持随时说话打断，或连续补充分句自动排队执行。<br><br>"
        "⌨ <b>快捷输入框 & 下一步建议</b>：按 <code>Ctrl+Shift+Space</code> 呼出面板打字；每次执行后会在上方生成 3 个建议胶囊，点击即可继续。"
        "</div>",
    ),
    (
        "4 / 4 · 随时接管与安全保障",
        "可控、可中断、可保护隐私",
        "<div style='background:rgba(255,255,255,0.04); border:1px solid rgba(255,255,255,0.08); border-radius:10px; padding:12px; line-height:1.7;'>"
        "🖱 <b>接管控制</b>：执行过程中正常移动鼠标<b>不会中断</b>；若需中途接管，<b>连续点击两次鼠标左键</b>或按键盘即可立即停止。<br><br>"
        "🛑 <b>紧急急停</b>：1 秒内<b>连按两次 Esc</b>，立即终止所有动作并释放按键。<br><br>"
        "🛡 <b>安全模式 / 完全访问</b>：面板顶部 <code>🛡 安全</code> 按钮可切换权限（安全模式下发送、删除、支付会弹窗确认）；"
        "隐私应用窗口（如密码管理器）截图前会自动涂黑。"
        "</div>",
    ),
]


class OnboardingDialog(QDialog):
    """首次使用引导教程弹窗。"""

    open_settings_requested = Signal()

    def __init__(self, settings: Settings, parent=None):
        super().__init__(parent)
        self.s = settings
        self.setWindowTitle("Freefall 新手使用引导")
        self.setWindowFlag(Qt.WindowStaysOnTopHint)
        self.setFixedWidth(560)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(14)

        self.step_badge = QLabel("", objectName="Muted")
        self.step_badge.setStyleSheet("color:#38bdf8; font-weight:600; font-size:12px;")
        root.addWidget(self.step_badge)

        self.stack = QStackedWidget()
        for _badge, title, body in _STEPS:
            page = QFrame(objectName="SettingsPage")
            pl = QVBoxLayout(page)
            pl.setContentsMargins(4, 2, 4, 4)
            pl.setSpacing(10)
            t_lbl = QLabel(title)
            t_lbl.setStyleSheet("font-size:18px; font-weight:700; color:#f4f4f5;")
            b_lbl = QLabel(body, wordWrap=True, textFormat=Qt.RichText)
            b_lbl.setOpenExternalLinks(True)
            b_lbl.setTextInteractionFlags(Qt.TextBrowserInteraction)
            pl.addWidget(t_lbl)
            pl.addWidget(b_lbl)
            pl.addStretch(1)
            self.stack.addWidget(page)
        root.addWidget(self.stack, 1)

        # 底部进度点与按钮
        foot = QHBoxLayout()
        self.dots: list[QLabel] = []
        for _ in _STEPS:
            d = QLabel("●")
            d.setStyleSheet("font-size:10px; color:#3f3f46; padding:0 2px;")
            self.dots.append(d)
            foot.addWidget(d)
        foot.addStretch(1)

        self.skip_btn = QPushButton("跳过")
        self.skip_btn.clicked.connect(self.reject)
        self.prev_btn = QPushButton("上一步")
        self.prev_btn.clicked.connect(lambda: self.go_step(self.stack.currentIndex() - 1))
        self.next_btn = QPushButton("下一步")
        self.next_btn.setStyleSheet(
            "QPushButton { background:#2563eb; color:#fff; border:none; border-radius:6px; padding:6px 14px; font-weight:600; }"
            "QPushButton:hover { background:#3b82f6; }"
        )
        self.next_btn.clicked.connect(self._on_next)
        self.cfg_btn = QPushButton("前往配置设置")
        self.cfg_btn.setStyleSheet(
            "QPushButton { background:#0891b2; color:#fff; border:none; border-radius:6px; padding:6px 14px; font-weight:600; }"
            "QPushButton:hover { background:#06b6d4; }"
        )
        self.cfg_btn.clicked.connect(self._on_open_settings)

        foot.addWidget(self.skip_btn)
        foot.addWidget(self.prev_btn)
        foot.addWidget(self.cfg_btn)
        foot.addWidget(self.next_btn)
        root.addLayout(foot)

        self.go_step(0)

    def go_step(self, idx: int) -> None:
        idx = max(0, min(len(_STEPS) - 1, idx))
        self.stack.setCurrentIndex(idx)
        self.step_badge.setText(_STEPS[idx][0])
        for i, d in enumerate(self.dots):
            d.setStyleSheet(
                f"font-size:10px; padding:0 2px; color:{'#38bdf8' if i == idx else '#3f3f46'};"
            )
        is_first = idx == 0
        is_last = idx == len(_STEPS) - 1
        self.prev_btn.setVisible(not is_first)
        self.cfg_btn.setVisible(is_last)
        self.next_btn.setText("开始使用" if is_last else "下一步")

    def _on_next(self) -> None:
        idx = self.stack.currentIndex()
        if idx < len(_STEPS) - 1:
            self.go_step(idx + 1)
        else:
            self.accept()

    def _on_open_settings(self) -> None:
        self.accept()
        self.open_settings_requested.emit()
