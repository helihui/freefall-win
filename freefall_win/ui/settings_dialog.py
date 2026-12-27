"""设置窗口：模型 / 语音 / 行为 / 隐私。API Key 存入 Windows 凭据管理器。"""
from __future__ import annotations

import threading

from PySide6.QtCore import Qt, QTimer, Signal, Slot
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QProgressBar, QPushButton, QSpinBox, QTabWidget, QVBoxLayout, QWidget, QPlainTextEdit)

from freefall_win.core import config
from freefall_win.core.config import LIVE_CHOICES, MODES, PRESETS, STT_CHOICES, Settings
from freefall_win.desktop.executor import installed_apps
from .theme import eye_icon as app_icon_eye

DISCLOSURE = (
    "<b>什么会离开你的电脑</b><br><br>"
    "Freefall 工作时，会把<b>当前屏幕截图</b>、<b>你的指令</b>以及<b>前台应用的界面文字</b>（无障碍信息，"
    "<u>从不读取密码框内容</u>）发送给你选择的模型提供方；按住说话时的<b>录音</b>发送给语音识别服务。"
    "<br><br>• API Key 只保存在 Windows 凭据管理器，不写入任何文件或日志<br>"
    "• 没有任何遥测；耗时日志只保存在本机 %APPDATA%\\FreefallWin<br>"
    "• 想让一切都留在本机：选择 Ollama / LM Studio 本地模型 + 本地语音识别<br>"
    "• 覆盖层与面板不会出现在发给模型的截图中<br><br>"
    "<b>安全</b>：发送、删除、支付、输入密码前会先问你；Esc 连按两次立即停止一切；"
    "驾驶模式下连续点击鼠标左键或按键盘，它就交还控制。")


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
        eye = self.key.addAction(app_icon_eye(), QLineEdit.TrailingPosition)
        eye.setToolTip("显示/隐藏 Key")
        eye.triggered.connect(lambda: self.key.setEchoMode(
            QLineEdit.Normal if self.key.echoMode() == QLineEdit.Password else QLineEdit.Password))
        self.base = QLineEdit(placeholderText="留空使用默认地址")
        self.fmt = QComboBox()
        for k, lbl in [
            ("", "跟随预设"),
            ("openai", "OpenAI 兼容 (Chat Completions)"),
            ("openai-cu", "OpenAI Computer Use (Responses API)"),
            ("gemini", "Gemini (流式视觉)"),
            ("gemini-cu", "Gemini Computer Use (原生桌面工具)"),
            ("anthropic", "Anthropic Messages"),
            ("anthropic-cu", "Anthropic Computer Use (computer_20250124)"),
            ("cli-codex", "Codex CLI (本机订阅会话)"),
            ("cli-claude", "Claude Code CLI (本机订阅会话)"),
            ("cli-gemini", "Gemini CLI (本机订阅会话)"),
            ("cli-opencode", "OpenCode CLI (本机订阅会话)"),
        ]:
            self.fmt.addItem(lbl, k)
        self.space = QComboBox()
        for k, lbl in [("auto", "自动"), ("pixels", "截图像素"), ("norm1000", "0-1000 网格（Gemini/Qwen3-VL）")]:
            self.space.addItem(lbl, k)
        self.grounder_url = QLineEdit(placeholderText="可选：UI-TARS/Ollama http:// 或 Dexter ws://，留空用主模型两阶段精修")
        self.grounder_model = QLineEdit(placeholderText="可选：如 UI-TARS-1.5-7B / qwen2.5vl:7b")
        self.grounder_refine = QCheckBox("启用 2x 高清局部放大二次精修坐标（更准）")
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
        f.addRow("定位模型地址", self.grounder_url)
        f.addRow("定位模型名", self.grounder_model)
        f.addRow("", self.grounder_refine)
        self._provider_id = self.provider.currentData()
        self.provider.currentIndexChanged.connect(self._provider_changed)
        tabs.addTab(pm, "模型")

        # ---------------- 语音
        pv = QWidget(objectName="SettingsPage")
        f2 = QFormLayout(pv)
        self.stt = QComboBox()
        for k, lbl in STT_CHOICES.items():
            self.stt.addItem(lbl, k)
        self.stt_model = QLineEdit(placeholderText="如 mimo-v2.5-asr（留空用默认）")
        self.stt_base = QLineEdit(placeholderText="如 https://api.xiaomimimo.com/v1")
        self.stt_key = QLineEdit(echoMode=QLineEdit.Password, placeholderText="填入 MiMo / Groq / 自定义转写 Key")
        self.mimo_key_hint = QLabel(
            '获取小米 MiMo 密钥：<a href="https://mimo.mi.com/platform/console/api-keys" '
            'style="color:#38bdf8;">https://mimo.mi.com/platform/console/api-keys</a>',
            objectName="Muted",
        )
        self.mimo_key_hint.setOpenExternalLinks(True)
        self.mimo_key_hint.setTextInteractionFlags(Qt.TextBrowserInteraction)
        self.lang = QComboBox(editable=True)
        for k in ["zh", "en", "ja", "ko", ""]:
            self.lang.addItem(k or "自动", k)
        self.tts = QCheckBox("用系统语音朗读回复（离线）")
        self.voice = QLineEdit(placeholderText="语音名关键字，如 Huihui / Xiaoxiao，留空自动")
        self.ptt = QLineEdit()
        self.bar = QLineEdit()
        self.mic_device = QComboBox()
        self.mic_device.addItem("自动（仅真实物理麦克风，优先硬件降噪）", "")
        from freefall_win.voice.audio import list_microphones
        for _idx, name in list_microphones():
            self.mic_device.addItem(name, name)
        self.mic_sens = QComboBox()
        for k, lbl in [("very_near", "超近场（贴近麦克风，极强抗干扰）"),
                       ("near", "近场（推荐，过滤远处杂音与外放）"),
                       ("normal", "标准（安静环境）")]:
            self.mic_sens.addItem(lbl, k)
        self.block_sys_audio = QCheckBox("屏蔽电脑音频外放（扬声器出声时自动压制串音）")
        self.aec_cb = QCheckBox("启用 WASAPI 环回自适应声学回声消除（AEC，外放时也可说话）")
        self.mic_meter_bar = QProgressBar(minimum=0, maximum=100, value=0, textVisible=False)
        self.mic_meter_bar.setFixedHeight(8)
        self.mic_meter_bar.setStyleSheet("QProgressBar { background: rgba(255,255,255,14); border-radius: 4px; }"
                                         "QProgressBar::chunk { background: #22d3ee; border-radius: 4px; }")
        self.mic_meter_btn = QPushButton("测试麦克风")
        self.mic_meter_btn.setCheckable(True)
        self.mic_meter_btn.toggled.connect(self._toggle_mic_meter)
        self._meter_stream = None
        self._meter_level = 0.0
        self._meter_timer = QTimer(self, interval=40, timeout=lambda: self.mic_meter_bar.setValue(int(self._meter_level * 100)))
        self.live_backend = QComboBox()
        for k, lbl in LIVE_CHOICES.items():
            self.live_backend.addItem(lbl, k)
        self.live_model = QLineEdit(placeholderText="留空用默认（gemini-4-live / gpt-realtime-2.1）")
        f2.addRow("麦克风", self.mic_device)
        mrow2 = QHBoxLayout()
        mrow2.addWidget(self.mic_meter_btn)
        mrow2.addWidget(self.mic_meter_bar, 1)
        f2.addRow("实时电平", mrow2)
        f2.addRow("拾音距离", self.mic_sens)
        f2.addRow("", self.block_sys_audio)
        f2.addRow("", self.aec_cb)
        f2.addRow("Live 实时引擎", self.live_backend)
        f2.addRow("Live 模型", self.live_model)
        f2.addRow("语音识别", self.stt)
        f2.addRow("识别模型", self.stt_model)
        f2.addRow("识别地址", self.stt_base)
        f2.addRow("识别 Key", self.stt_key)
        f2.addRow("", self.mimo_key_hint)
        f2.addRow("语言", self.lang)
        self.stt_test_btn = QPushButton("测试语音识别")
        self.dl_sherpa_btn = QPushButton("下载离线 SenseVoice")
        self.dl_sherpa_btn.clicked.connect(self._download_sherpa)
        self.stt_test_out = QLabel(objectName="Muted")
        self.stt_test_out.setMinimumWidth(10)
        self.stt_test_btn.clicked.connect(self._test_stt)
        srow = QHBoxLayout()
        srow.addWidget(self.stt_test_btn)
        srow.addWidget(self.dl_sherpa_btn)
        srow.addWidget(self.stt_test_out, 1)
        f2.addRow("", srow)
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
        self.full_access_cb = QCheckBox("允许完全访问（高风险：免确认且放行所有命令，建议仅用于可信任务）")
        self.input_mode = QComboBox()
        for k, lbl in [("append", "追加输入（保留框内已有内容，默认）"), ("replace", "清空后放入（先全选清除再输入）")]:
            self.input_mode.addItem(lbl, k)
        self.takeover = QCheckBox("驾驶/演练模式下，我一动鼠标键盘就停止")
        self.elements = QCheckBox("读取前台应用的无障碍元素（更准更快）")
        self.som = QCheckBox("视觉编号标注 (SoM)：在发给模型的截图中标出 #N 控件编号")
        self.verify = QCheckBox("动作后即时自验证：未生效时自动降级重试")
        self.memory_cb = QCheckBox("自动学习成功操作记忆（同类任务越用越快）")
        self.autostart = QCheckBox("开机自动启动 Freefall")
        self.turns = QSpinBox(minimum=1, maximum=100)
        self.img = QSpinBox(minimum=640, maximum=2560, singleStep=128)
        f3.addRow("默认模式", self.mode)
        f3.addRow("输入框内容", self.input_mode)
        f3.addRow("", self.confirm)
        f3.addRow("", self.full_access_cb)
        f3.addRow("", self.takeover)
        f3.addRow("", self.elements)
        f3.addRow("", self.som)
        f3.addRow("", self.verify)
        f3.addRow("", self.memory_cb)
        f3.addRow("", self.autostart)
        f3.addRow("最大步数", self.turns)
        self.long_mode = QComboBox()
        for k, lbl in [("auto", "自动（短任务极速 / 长任务启用台账与验证门）"),
                       ("always", "总是启用长任务台账"),
                       ("never", "关闭（仅走短任务极速路径）")]:
            self.long_mode.addItem(lbl, k)
        self.long_turns = QSpinBox(minimum=30, maximum=300, singleStep=10)
        self.verify_done_cb = QCheckBox("长任务完成前独立验证门（核对台账与实际状态）")
        self.ask_enabled_cb = QCheckBox("允许长任务遇到歧义时主动暂停提问 (ask)")
        f3.addRow("长任务模式", self.long_mode)
        f3.addRow("长任务上限", self.long_turns)
        f3.addRow("", self.verify_done_cb)
        f3.addRow("", self.ask_enabled_cb)
        f3.addRow("截图长边", self.img)
        self.role_prompt = QPlainTextEdit()
        self.role_prompt.setPlaceholderText("定义助手角色，例如：你是我的 Windows 桌面助手。")
        self.role_prompt.setMaximumHeight(72)
        self.action_rules = QPlainTextEdit()
        self.action_rules.setPlaceholderText("每行一条规则，例如：优先本地应用；优先点击界面，找不到时再搜索网页。")
        self.action_rules.setMaximumHeight(96)
        f3.addRow("系统角色", self.role_prompt)
        f3.addRow("操作规则", self.action_rules)
        self.scan_apps_btn = QPushButton("扫描开始菜单应用")
        self.scan_apps_out = QLabel("应用目录首次使用时会自动扫描并缓存")
        self.scan_apps_btn.clicked.connect(self._scan_apps)
        app_row = QHBoxLayout()
        app_row.addWidget(self.scan_apps_btn)
        app_row.addWidget(self.scan_apps_out, 1)
        f3.addRow("本地应用", app_row)
        tabs.addTab(pb, "行为")

        # ---------------- 隐私
        pp = QWidget(objectName="SettingsPage")
        l4 = QVBoxLayout(pp)
        pf = QFormLayout()
        self.privacy_apps = QLineEdit(placeholderText="逗号分隔，如：1password,keepass,bitwarden,微信")
        pf.addRow("隐私遮罩应用", self.privacy_apps)
        pf.addRow("", QLabel("命中这些名称的窗口将在截图前自动涂黑，且绝不读取其界面文字", objectName="Muted"))
        self.private_app = QLineEdit(placeholderText="留空关闭；填入应用名如 excel.exe 则进入单应用 Private 模式")
        pf.addRow("单应用白名单", self.private_app)
        pf.addRow("", QLabel("开启后仅许查看并操作该应用，不写历史记录，且拒绝跨应用 MCP 请求", objectName="Muted"))
        mrow = QHBoxLayout()
        self.clear_mem_btn = QPushButton("清除已学习的操作记忆")
        self.clear_mem_out = QLabel(objectName="Muted")
        self.clear_mem_btn.clicked.connect(self._clear_memory)
        mrow.addWidget(self.clear_mem_btn)
        mrow.addWidget(self.clear_mem_out, 1)
        pf.addRow("操作记忆", mrow)
        l4.addLayout(pf)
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
        self.grounder_url.setText(s.grounder_url)
        self.grounder_model.setText(s.grounder_model)
        self.grounder_refine.setChecked(s.grounder_refine)
        self.fmt.setCurrentIndex(max(0, self.fmt.findData(s.api_format)))
        self.space.setCurrentIndex(max(0, self.space.findData(s.coord_space)))
        self.stt.setCurrentIndex(max(0, self.stt.findData(s.stt)))
        self.mic_device.setCurrentIndex(max(0, self.mic_device.findData(s.mic_device)))
        self.mic_sens.setCurrentIndex(max(0, self.mic_sens.findData(s.mic_sensitivity)))
        self.block_sys_audio.setChecked(s.block_system_audio)
        self.aec_cb.setChecked(s.aec_enabled)
        from freefall_win.voice import sherpa_asr
        if sherpa_asr.is_ready():
            self.dl_sherpa_btn.setText("离线模型已就绪")
            self.dl_sherpa_btn.setEnabled(False)
        self.live_backend.setCurrentIndex(max(0, self.live_backend.findData(s.live_backend)))
        self.live_model.setText(s.live_model)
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
        self.full_access_cb.setChecked(s.full_access)
        self.input_mode.setCurrentIndex(max(0, self.input_mode.findData(s.input_mode)))
        self.takeover.setChecked(s.user_takeover)
        self.elements.setChecked(s.use_elements)
        self.som.setChecked(s.som_overlay)
        self.verify.setChecked(s.verify_actions)
        self.memory_cb.setChecked(s.workflow_memory)
        self.privacy_apps.setText(s.privacy_apps)
        self.private_app.setText(s.private_app)
        from freefall_win.core import memory as _mem
        from freefall_win.desktop import win32 as _w32
        self.autostart.setChecked(_w32.get_autostart())
        self.clear_mem_out.setText(f"已学习 {len(_mem.load_all())} 条")
        self.turns.setValue(s.max_turns)
        self.long_mode.setCurrentIndex(max(0, self.long_mode.findData(s.long_task_mode)))
        self.long_turns.setValue(s.max_turns_long)
        self.verify_done_cb.setChecked(s.verify_done)
        self.ask_enabled_cb.setChecked(s.ask_enabled)
        self.img.setValue(s.image_max)
        self.role_prompt.setPlainText(s.system_role)
        self.action_rules.setPlainText(s.action_rules)
        if config.has_key("groq"):
            self.stt_key.setPlaceholderText("已保存（留空不修改）")

    def _scan_apps(self):
        self.scan_apps_btn.setEnabled(False)
        self.scan_apps_out.setText("正在扫描…")

        def run():
            try:
                count = len(installed_apps(refresh=True))
                msg = f"已扫描并缓存 {count} 个开始菜单应用"
            except Exception as e:
                msg = f"扫描失败：{e}"
            from PySide6.QtCore import QMetaObject, Q_ARG
            QMetaObject.invokeMethod(self, "_scan_apps_done", Qt.QueuedConnection, Q_ARG(str, msg))

        threading.Thread(target=run, daemon=True).start()

    @Slot(str)
    def _scan_apps_done(self, msg: str):
        self.scan_apps_out.setText(msg)
        self.scan_apps_btn.setEnabled(True)

    def _provider_changed(self):
        pid = self.provider.currentData()
        changed = pid != self._provider_id
        p = PRESETS[pid]
        self.model.clear()
        self.model.addItems(list(p.models) or ([p.model] if p.model else []))
        self.model.setCurrentText(p.model if pid != self.s.provider or not self.s.model else self.s.model)
        if changed:
            self.key.clear()
            self._provider_id = pid
        self.key.setEnabled(p.needs_key or pid == "custom")
        saved = config.get_key(pid) if (p.needs_key or pid == "custom") else ""
        self.key.setPlaceholderText((f"已保存 {config.mask_key(saved)}（留空不修改）" if saved else "粘贴 API Key")
                                    if p.needs_key or pid == "custom" else
                                    ("复用本机已登录 CLI 订阅会话（无需 Key）" if p.format.startswith("cli-") else "无需 Key"))
        self.base.setPlaceholderText(
            "无需填写（调用本机 CLI）" if p.format.startswith("cli-") else (p.base_url or "必填：例如 https://api.example.com/v1")
        )
        if pid != self.s.provider:
            self.base.clear()

    def _collect(self) -> Settings:
        s = Settings(**{k: getattr(self.s, k) for k in self.s.__dataclass_fields__})
        s.provider = self.provider.currentData()
        s.model = self.model.currentText().strip()
        s.base_url = self.base.text().strip()
        s.grounder_url = self.grounder_url.text().strip()
        s.grounder_model = self.grounder_model.text().strip()
        s.grounder_refine = self.grounder_refine.isChecked()
        s.api_format = self.fmt.currentData()
        s.coord_space = self.space.currentData()
        s.stt = self.stt.currentData()
        s.mic_device = self.mic_device.currentData() or ""
        s.mic_sensitivity = self.mic_sens.currentData() or "near"
        s.block_system_audio = self.block_sys_audio.isChecked()
        s.aec_enabled = self.aec_cb.isChecked()
        s.live_backend = self.live_backend.currentData()
        s.live_model = self.live_model.text().strip()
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
        s.full_access = self.full_access_cb.isChecked()
        s.input_mode = self.input_mode.currentData() or "append"
        s.user_takeover = self.takeover.isChecked()
        s.use_elements = self.elements.isChecked()
        s.som_overlay = self.som.isChecked()
        s.verify_actions = self.verify.isChecked()
        s.workflow_memory = self.memory_cb.isChecked()
        s.privacy_apps = self.privacy_apps.text().strip()
        s.private_app = self.private_app.text().strip()
        s.max_turns = self.turns.value()
        s.long_task_mode = self.long_mode.currentData() or "auto"
        s.max_turns_long = self.long_turns.value()
        s.verify_done = self.verify_done_cb.isChecked()
        s.ask_enabled = self.ask_enabled_cb.isChecked()
        s.image_max = self.img.value()
        s.system_role = self.role_prompt.toPlainText().strip()
        s.action_rules = self.action_rules.toPlainText().strip()
        return s

    def _store_keys(self, s: Settings):
        k = config.clean_key(self.key.text())
        if k:
            config.set_key(s.provider, k)
            if k != self.key.text():
                self.key.setText(k)  # 显示清理后的 Key（去掉了空格/引号/Bearer 前缀）
        sk = config.clean_key(self.stt_key.text())
        if sk:
            config.set_key("custom_stt" if s.stt == "custom" else "groq", sk)

    def _test(self):
        s = self._collect()
        try:
            self._store_keys(s)  # 保存但不清空输入框
        except OSError as e:
            self._test_done(f"✕ 无法保存 Key 到凭据管理器：{e}")
            return
        key = config.get_key(s.provider)
        used = "本机 CLI 会话" if s.effective_format().startswith("cli-") else (f"Key {config.mask_key(key)}" if key else "未设置 Key")
        self.test_out.setText(f"测试中…（{used}）")
        self.test_btn.setEnabled(False)

        def run():
            from freefall_win.providers.llm import Msg, make_provider
            import time
            t0 = time.perf_counter()
            try:
                p = make_provider(s)
                ev = threading.Event()
                out = "".join(p.stream("Reply with exactly: done \"ok\"", [Msg("user", "ping")], ev))
                msg = f"✓ 可用（{(time.perf_counter() - t0) * 1000:.0f}ms）：{out.strip()[:40]}"
            except Exception as e:  # noqa: BLE001
                msg = f"✕ {e}（使用的 {used}）"
            from PySide6.QtCore import QMetaObject, Q_ARG
            QMetaObject.invokeMethod(self, "_test_done", Qt.QueuedConnection, Q_ARG(str, msg))

        threading.Thread(target=run, daemon=True).start()

    @Slot(str)
    def _test_done(self, msg: str):
        short = msg if len(msg) <= 90 else msg[:88] + "…"
        self.test_out.setText(short)
        self.test_out.setToolTip(msg)  # 悬停看完整错误
        self.test_out.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.test_btn.setEnabled(True)

    def _test_stt(self):
        s = self._collect()
        try:
            self._store_keys(s)
        except OSError as e:
            self._stt_test_done(f"✕ 无法保存 Key：{e}")
            return
        self.stt_test_out.setText("正在生成测试语音并识别…")
        self.stt_test_btn.setEnabled(False)

        def run():
            import os, tempfile, time, wave
            from freefall_win.voice.audio import transcribe
            t0 = time.perf_counter()
            tmp = os.path.join(tempfile.gettempdir(), "freefall_stt_test.wav")
            try:
                import pythoncom, win32com.client
                pythoncom.CoInitialize()
                st = win32com.client.Dispatch("SAPI.SpFileStream")
                fmt = win32com.client.Dispatch("SAPI.SpAudioFormat")
                fmt.Type = 18  # 16kHz 16bit mono
                st.Format = fmt
                st.Open(tmp, 3, False)
                sp = win32com.client.Dispatch("SAPI.SpVoice")
                sp.AudioOutputStream = st
                sp.Speak("打开记事本")
                st.Close()
                with wave.open(tmp, "rb") as w:
                    pcm = w.readframes(w.getnframes())
                out = transcribe(pcm, s)
                msg = f"✓ 可用（{(time.perf_counter() - t0) * 1000:.0f}ms）：{out or '(空)'}"
            except Exception as e:  # noqa: BLE001
                msg = f"✕ {e}"
            finally:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            from PySide6.QtCore import QMetaObject, Q_ARG
            QMetaObject.invokeMethod(self, "_stt_test_done", Qt.QueuedConnection, Q_ARG(str, msg))

        threading.Thread(target=run, daemon=True).start()

    @Slot(str)
    def _stt_test_done(self, msg: str):
        short = msg if len(msg) <= 90 else msg[:88] + "…"
        self.stt_test_out.setText(short)
        self.stt_test_out.setToolTip(msg)
        self.stt_test_out.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.stt_test_btn.setEnabled(True)

    def _toggle_mic_meter(self, on: bool):
        if on:
            from freefall_win.voice.audio import RATE, analyze_voice_frame, open_mic_stream
            self._meter_level = 0.0

            def on_pcm(b: bytes):
                v_rms, _r, _s = analyze_voice_frame(b, RATE)
                self._meter_level = 0.55 * self._meter_level + 0.45 * min(1.0, v_rms * 16)

            try:
                self._meter_stream = open_mic_stream(self.mic_device.currentData() or "", RATE, 50, on_pcm)
                self._meter_timer.start()
                self.mic_meter_btn.setText("停止测试")
            except Exception as e:  # noqa: BLE001
                self.stt_test_out.setText(f"✕ {e}")
                self.mic_meter_btn.setChecked(False)
        else:
            self._meter_timer.stop()
            if self._meter_stream is not None:
                try:
                    self._meter_stream.stop()
                    self._meter_stream.close()
                except Exception:
                    pass
                self._meter_stream = None
            self._meter_level = 0.0
            self.mic_meter_bar.setValue(0)
            self.mic_meter_btn.setText("测试麦克风")

    def closeEvent(self, e):
        self._toggle_mic_meter(False)
        super().closeEvent(e)

    def _download_sherpa(self):
        self.dl_sherpa_btn.setEnabled(False)
        self.stt_test_out.setText("准备下载 SenseVoice 模型…")

        def run():
            from PySide6.QtCore import QMetaObject, Q_ARG
            from freefall_win.voice import sherpa_asr
            try:
                sherpa_asr.download_model(
                    lambda msg: QMetaObject.invokeMethod(self, "_stt_test_done", Qt.QueuedConnection, Q_ARG(str, msg))
                )
                QMetaObject.invokeMethod(self, "_sherpa_ready", Qt.QueuedConnection)
            except Exception as e:  # noqa: BLE001
                QMetaObject.invokeMethod(self, "_stt_test_done", Qt.QueuedConnection, Q_ARG(str, f"✕ {e}"))
                QMetaObject.invokeMethod(self, "_sherpa_fail", Qt.QueuedConnection)

        threading.Thread(target=run, daemon=True).start()

    @Slot()
    def _sherpa_ready(self):
        self.dl_sherpa_btn.setText("离线模型已就绪")
        self.dl_sherpa_btn.setEnabled(False)
        self.stt_test_out.setText("✓ SenseVoice 离线模型已就绪，可将语音识别切为“端侧极速 SenseVoice”")

    @Slot()
    def _sherpa_fail(self):
        self.dl_sherpa_btn.setEnabled(True)

    def _clear_memory(self):
        from freefall_win.core import memory as _mem
        n = _mem.clear()
        self.clear_mem_out.setText(f"已清除 {n} 条")

    def _save(self):
        s = self._collect()
        if s.provider == "custom" and not s.base_url:
            self.test_out.setText("自定义 API 需要填写接口地址")
            return
        self._store_keys(s)
        import sys
        from pathlib import Path
        from freefall_win.desktop import win32 as _w32
        exe = Path(sys.executable)
        pyw = exe.with_name("pythonw.exe")
        cmd = f'"{pyw if pyw.exists() else exe}" -m freefall_win'
        _w32.set_autostart(self.autostart.isChecked(), cmd)
        s.disclosure_accepted = True
        s.save()
        self.saved.emit(s)
        self.accept()
