"""设置窗口：模型 / 语音 / 行为 / 隐私。API Key 存入 Windows 凭据管理器。"""
from __future__ import annotations

import threading

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QPushButton, QSpinBox, QTabWidget, QVBoxLayout, QWidget)

from .. import config
from ..config import MODES, PRESETS, STT_CHOICES, Settings

DISCLOSURE = (
    "<b>什么会离开你的电脑</b><br><br>"
    "Freefall 工作时，会把<b>当前屏幕截图</b>、<b>你的指令</b>以及<b>前台应用的界面文字</b>（无障碍信息，"
    "<u>从不读取密码框内容</u>）发送给你选择的模型提供方；按住说话时的<b>录音</b>发送给语音识别服务。"
    "<br><br>• API Key 只保存在 Windows 凭据管理器，不写入任何文件或日志<br>"
    "• 没有任何遥测；耗时日志只保存在本机 %APPDATA%\\FreefallWin<br>"
    "• 想让一切都留在本机：选择 Ollama / LM Studio 本地模型 + 本地语音识别<br>"
    "• 覆盖层与面板不会出现在发给模型的截图中<br><br>"
    "<b>安全</b>：发送、删除、支付、输入密码前会先问你；Esc 连按两次立即停止一切；"
    "驾驶模式下你一动鼠标或键盘，它就交还控制。")


class SettingsDialog(QDialog):
    saved = Signal(object)

    def __init__(self, settings: Settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Freefall 设置")
        self.setWindowFlag(Qt.WindowStaysOnTopHint)
        self.setMinimumWidth(560)
        self.s = settings
        tabs = QTabWidget()

        # ---------------- 模型
        pm = QWidget(objectName="SettingsPage")
        f = QFormLayout(pm)
        self.provider = QComboBox()
        for p in PRESETS.values():
            self.provider.addItem(p.label, p.id)
        self.model = QComboBox(editable=True)
        self.key = QLineEdit(echoMode=QLineEdit.Password)
        self.base = QLineEdit(placeholderText="留空使用默认地址")
        self.fmt = QComboBox()
        for k, lbl in [("", "跟随预设"), ("openai", "OpenAI 兼容 (Chat Completions)"), ("anthropic", "Anthropic Messages"), ("gemini", "Gemini")]:
            self.fmt.addItem(lbl, k)
        self.space = QComboBox()
        for k, lbl in [("auto", "自动"), ("pixels", "截图像素"), ("norm1000", "0-1000 网格（Gemini/Qwen3-VL）")]:
            self.space.addItem(lbl, k)
        self.test_btn = QPushButton("测试连接")
        self.test_out = QLabel(objectName="Muted")
        self.test_out.setMinimumWidth(10)
        self.test_btn.clicked.connect(self._test)
        f.addRow("提供方", self.provider)
        f.addRow("模型", self.model)
        f.addRow("API Key", self.key)
        f.addRow("接口地址", self.base)
        f.addRow("接口协议", self.fmt)
        f.addRow("坐标系", self.space)
        row = QHBoxLayout()
        row.addWidget(self.test_btn)
        row.addWidget(self.test_out, 1)
        f.addRow("", row)
        self.provider.currentIndexChanged.connect(self._provider_changed)
        tabs.addTab(pm, "模型")

        # ---------------- 语音
        pv = QWidget(objectName="SettingsPage")
        f2 = QFormLayout(pv)
        self.stt = QComboBox()
        for k, lbl in STT_CHOICES.items():
            self.stt.addItem(lbl, k)
        self.stt_model = QLineEdit(placeholderText="留空用默认")
        self.stt_base = QLineEdit(placeholderText="自定义转写接口，如 https://host/v1")
        self.stt_key = QLineEdit(echoMode=QLineEdit.Password, placeholderText="Groq / 自定义转写的 Key（可选）")
        self.lang = QComboBox(editable=True)
        for k in ["zh", "en", "ja", "ko", ""]:
            self.lang.addItem(k or "自动", k)
        self.tts = QCheckBox("用系统语音朗读回复（离线）")
        self.voice = QLineEdit(placeholderText="语音名关键字，如 Huihui / Xiaoxiao，留空自动")
        self.ptt = QLineEdit()
        self.bar = QLineEdit()
        f2.addRow("语音识别", self.stt)
        f2.addRow("识别模型", self.stt_model)
        f2.addRow("识别地址", self.stt_base)
        f2.addRow("识别 Key", self.stt_key)
        f2.addRow("语言", self.lang)
        f2.addRow("", self.tts)
        f2.addRow("播报音色", self.voice)
        f2.addRow("按住说话", self.ptt)
        f2.addRow("打开输入框", self.bar)
        f2.addRow("", QLabel("热键写法：ctrl+win、ctrl+shift+space、ralt、f9 等", objectName="Muted"))
        tabs.addTab(pv, "语音")

        # ---------------- 行为
        pb = QWidget(objectName="SettingsPage")
        f3 = QFormLayout(pb)
        self.mode = QComboBox()
        for k, lbl in MODES.items():
            self.mode.addItem(lbl, k)
        self.confirm = QCheckBox("发送、删除、支付、输入密码前先问我")
        self.takeover = QCheckBox("驾驶/演练模式下，我一动鼠标键盘就停止")
        self.elements = QCheckBox("读取前台应用的无障碍元素（更准更快）")
        self.turns = QSpinBox(minimum=1, maximum=100)
        self.img = QSpinBox(minimum=640, maximum=2560, singleStep=128)
        f3.addRow("默认模式", self.mode)
        f3.addRow("", self.confirm)
        f3.addRow("", self.takeover)
        f3.addRow("", self.elements)
        f3.addRow("最大步数", self.turns)
        f3.addRow("截图长边", self.img)
        tabs.addTab(pb, "行为")

        # ---------------- 隐私
        pp = QWidget(objectName="SettingsPage")
        l4 = QVBoxLayout(pp)
        lab = QLabel(DISCLOSURE, wordWrap=True, textFormat=Qt.RichText)
        l4.addWidget(lab)
        l4.addStretch(1)
        tabs.addTab(pp, "隐私与安全")

        lay = QVBoxLayout(self)
        lay.addWidget(tabs)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Save).setText("保存")
        bb.button(QDialogButtonBox.Cancel).setText("取消")
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self._load()

    # ------------------------------------------------------------
    def _load(self):
        s = self.s
        self.provider.setCurrentIndex(max(0, self.provider.findData(s.provider)))
        self._provider_changed()
        if s.model:
            self.model.setCurrentText(s.model)
        self.base.setText(s.base_url)
        self.fmt.setCurrentIndex(max(0, self.fmt.findData(s.api_format)))
        self.space.setCurrentIndex(max(0, self.space.findData(s.coord_space)))
        self.stt.setCurrentIndex(max(0, self.stt.findData(s.stt)))
        self.stt_model.setText(s.stt_model)
        self.stt_base.setText(s.stt_base_url)
        i = self.lang.findData(s.language)
        if i >= 0:
            self.lang.setCurrentIndex(i)
        else:
            self.lang.setCurrentText(s.language)
        self.tts.setChecked(s.tts)
        self.voice.setText(s.tts_voice)
        self.ptt.setText(s.ptt_hotkey)
        self.bar.setText(s.bar_hotkey)
        self.mode.setCurrentIndex(max(0, self.mode.findData(s.mode)))
        self.confirm.setChecked(s.confirmations)
        self.takeover.setChecked(s.user_takeover)
        self.elements.setChecked(s.use_elements)
        self.turns.setValue(s.max_turns)
        self.img.setValue(s.image_max)
        if config.has_key("groq"):
            self.stt_key.setPlaceholderText("已保存（留空不修改）")

    def _provider_changed(self):
        pid = self.provider.currentData()
        p = PRESETS[pid]
        self.model.clear()
        self.model.addItems(list(p.models) or ([p.model] if p.model else []))
        self.model.setCurrentText(p.model if pid != self.s.provider or not self.s.model else self.s.model)
        self.key.clear()
        self.key.setEnabled(p.needs_key or pid == "custom")
        self.key.setPlaceholderText(("已保存（留空不修改）" if config.has_key(pid) else "粘贴 API Key")
                                    if p.needs_key or pid == "custom" else "无需 Key")
        self.base.setPlaceholderText(p.base_url or "必填：例如 https://api.example.com/v1")
        if pid != self.s.provider:
            self.base.clear()

    def _collect(self) -> Settings:
        s = Settings(**{k: getattr(self.s, k) for k in self.s.__dataclass_fields__})
        s.provider = self.provider.currentData()
        s.model = self.model.currentText().strip()
        s.base_url = self.base.text().strip()
        s.api_format = self.fmt.currentData()
        s.coord_space = self.space.currentData()
        s.stt = self.stt.currentData()
        s.stt_model = self.stt_model.text().strip()
        s.stt_base_url = self.stt_base.text().strip()
        li = self.lang.findText(self.lang.currentText())
        s.language = self.lang.itemData(li) if li >= 0 else self.lang.currentText().strip()
        s.tts = self.tts.isChecked()
        s.tts_voice = self.voice.text().strip()
        s.ptt_hotkey = self.ptt.text().strip() or "ctrl+win"
        s.bar_hotkey = self.bar.text().strip() or "ctrl+shift+space"
        s.mode = self.mode.currentData()
        s.confirmations = self.confirm.isChecked()
        s.user_takeover = self.takeover.isChecked()
        s.use_elements = self.elements.isChecked()
        s.max_turns = self.turns.value()
        s.image_max = self.img.value()
        return s

    def _store_keys(self, s: Settings):
        if self.key.text().strip():
            config.set_key(s.provider, self.key.text().strip())
        if self.stt_key.text().strip():
            config.set_key("custom_stt" if s.stt == "custom" else "groq", self.stt_key.text().strip())

    def _test(self):
        s = self._collect()
        self._store_keys(s)
        self.key.clear()
        self.test_out.setText("测试中…")
        self.test_btn.setEnabled(False)

        def run():
            from ..providers import Msg, make_provider
            import time
            t0 = time.perf_counter()
            try:
                p = make_provider(s)
                ev = threading.Event()
                out = "".join(p.stream("Reply with exactly: done \"ok\"", [Msg("user", "ping")], ev))
                msg = f"✓ 可用（{(time.perf_counter() - t0) * 1000:.0f}ms）：{out.strip()[:40]}"
            except Exception as e:  # noqa: BLE001
                msg = f"✕ {e}"
            from PySide6.QtCore import QMetaObject, Q_ARG
            QMetaObject.invokeMethod(self, "_test_done", Qt.QueuedConnection, Q_ARG(str, msg))

        threading.Thread(target=run, daemon=True).start()

    @Slot(str)
    def _test_done(self, msg: str):
        self.test_out.setText(msg[:200])
        self.test_btn.setEnabled(True)

    def _save(self):
        s = self._collect()
        if s.provider == "custom" and not s.base_url:
            self.test_out.setText("自定义 API 需要填写接口地址")
            return
        self._store_keys(s)
        s.disclosure_accepted = True
        s.save()
        self.saved.emit(s)
        self.accept()
