"""设置（%APPDATA%/FreefallWin/settings.json）+ API Key（Windows 凭据管理器，绝不写入文件）+ 模型预设。"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path


def data_dir() -> Path:
    d = Path(os.environ.get("FREEFALL_HOME") or Path(os.environ.get("APPDATA", Path.home())) / "FreefallWin")
    d.mkdir(parents=True, exist_ok=True)
    return d


@dataclass(frozen=True)
class Preset:
    id: str
    label: str
    format: str            # openai | anthropic | gemini | demo
    base_url: str
    model: str
    env: tuple[str, ...]   # 兜底读取的环境变量
    models: tuple[str, ...] = ()
    space: str = "pixels"  # 模型习惯的坐标系：pixels | norm1000
    needs_key: bool = True


PRESETS: dict[str, Preset] = {p.id: p for p in [
    Preset("openai", "OpenAI", "openai", "https://api.openai.com/v1", "gpt-6-luna",
           ("OPENAI_API_KEY",), ("gpt-6-luna", "gpt-6", "gpt-5.5", "gpt-5.4-mini")),
    Preset("openai-cu", "OpenAI Computer Use", "openai-cu", "https://api.openai.com/v1", "computer-use-preview",
           ("OPENAI_API_KEY",), ("computer-use-preview", "gpt-6-luna", "gpt-5.5")),
    Preset("muse", "Meta Muse", "openai", "https://api.meta.ai/v1", "muse-spark-1.3",
           ("MODEL_API_KEY", "META_API_KEY", "MUSE_API_KEY"), ("muse-spark-1.3", "muse-spark-1.2", "muse-spark-1.1")),
    Preset("gemini", "Google Gemini", "gemini", "https://generativelanguage.googleapis.com/v1beta",
           "gemini-3.5-flash", ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
           ("gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-3.5-pro", "gemini-3.1-flash-lite"), space="norm1000"),
    Preset("gemini-cu", "Gemini Computer Use", "gemini-cu", "https://generativelanguage.googleapis.com/v1beta",
           "gemini-4-neon", ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
           ("gemini-4-neon", "gemini-2.5-computer-use-preview-10-2025"), space="pixels"),
    Preset("anthropic", "Anthropic Claude", "anthropic", "https://api.anthropic.com/v1", "claude-haiku-5.5",
           ("ANTHROPIC_API_KEY", "CLAUDE_API_KEY"), ("claude-haiku-5.5", "claude-sonnet-5", "claude-opus-5")),
    Preset("anthropic-cu", "Anthropic Computer Use", "anthropic-cu", "https://api.anthropic.com/v1", "claude-sonnet-5",
           ("ANTHROPIC_API_KEY", "CLAUDE_API_KEY"), ("claude-sonnet-5", "claude-opus-5", "claude-sonnet-4-5-20250929")),
    Preset("openrouter", "OpenRouter", "openai", "https://openrouter.ai/api/v1", "anthropic/claude-haiku-5.5",
           ("OPENROUTER_API_KEY",), ("anthropic/claude-haiku-5.5", "google/gemini-3.5-flash", "openai/gpt-6-luna",
                                     "meta/muse-spark-1.3", "qwen/qwen3-vl-plus")),
    Preset("qwen", "通义千问 (DashScope)", "openai", "https://dashscope.aliyuncs.com/compatible-mode/v1",
           "qwen3-vl-plus", ("DASHSCOPE_API_KEY",), ("qwen3-vl-plus", "qwen3-vl-flash", "qwen-vl-max-latest"), space="norm1000"),
    Preset("doubao", "豆包 (火山方舟)", "openai", "https://ark.cn-beijing.volces.com/api/v3",
           "doubao-seed-1-6-vision-250815", ("ARK_API_KEY",), ("doubao-seed-1-6-vision-250815",)),
    Preset("ollama", "Ollama (本地)", "openai", "http://localhost:11434/v1", "qwen2.5vl:7b", (),
           ("qwen2.5vl:7b", "gemma3:12b", "llama3.2-vision"), needs_key=False),
    Preset("lmstudio", "LM Studio (本地)", "openai", "http://localhost:1234/v1", "local-model", (), needs_key=False),
    Preset("codex-cli", "Codex CLI (本机订阅·免Key)", "cli-codex", "", "default", (),
           ("default", "gpt-5.4", "gpt-5.4-mini"), needs_key=False),
    Preset("claude-cli", "Claude Code CLI (本机订阅·免Key)", "cli-claude", "", "default", (),
           ("default", "sonnet", "opus", "haiku"), needs_key=False),
    Preset("gemini-cli", "Gemini CLI (本机订阅·免Key)", "cli-gemini", "", "default", (),
           ("default", "gemini-2.5-pro", "gemini-2.5-flash"), needs_key=False),
    Preset("opencode-cli", "OpenCode CLI (本机订阅·免Key)", "cli-opencode", "", "default", (),
           ("default",), needs_key=False),
    Preset("custom", "自定义 API", "openai", "", "", ("FREEFALL_API_KEY",)),
    Preset("demo", "演示（无需 Key）", "demo", "", "demo", (), needs_key=False),
]}

LIVE_CHOICES = {
    "vad": "免热键持续聆听（兼容任意模型，含 Muse / 自定义 API）",
    "gemini-live": "Gemini Live 实时语音+看屏（WebSocket 全双工）",
    "openai-realtime": "OpenAI Realtime 实时语音+看屏（WebSocket）",
}

STT_CHOICES = {
    "auto": "自动（跟随模型提供方）",
    "sherpa": "端侧极速 SenseVoice（Sherpa-ONNX 离线，<150ms）",
    "openai": "OpenAI 转写 (gpt-4o-mini-transcribe)",
    "gemini": "Gemini 转写",
    "groq": "Groq Whisper（极快）",
    "custom": "自定义 OpenAI 兼容转写",
    "local": "本地 faster-whisper（离线）",
}

MODES = {
    "dry-run": "演练：只规划和显示，不点击",
    "background": "后台：优先无障碍操作，指针归位",
    "drive": "驾驶：真鼠标真键盘",
    "guide": "引导：只讲解和指示，不操作",
}


@dataclass
class Settings:
    provider: str = "openai"
    model: str = ""
    base_url: str = ""
    api_format: str = ""            # 留空 = 预设的格式（自定义时可选 openai/anthropic/gemini）
    coord_space: str = "auto"       # auto | pixels | norm1000
    temperature: float = 0.2
    mode: str = "drive"
    confirmations: bool = True
    full_access: bool = False       # 允许完全访问：跳过所有高风险确认和命令拦截（请仅对可信任务开启）
    input_mode: str = "append"      # append(输入框有内容时默认追加) | replace(清空后放入内容)
    max_turns: int = 25
    long_task_mode: str = "auto"    # auto | always | never
    max_turns_long: int = 120       # 长任务轮次上限
    verify_done: bool = True        # 长任务 done 前是否过独立验证门
    ask_enabled: bool = True        # 是否允许模型向用户提问（关闭则退回 say+blocked）
    task_budget_minutes: int = 30   # 长任务墙钟预算（分钟），超限暂停并汇报部分进度
    image_max: int = 1280
    use_elements: bool = True
    som_overlay: bool = True        # Set-of-Mark：在发给模型的截图副本上画 #N 编号，大幅提升点击准确率
    intent_planning: bool = True    # 执行前先用 AI 理解用户口语并拆解步骤
    verify_actions: bool = True     # 关键动作后即时验证是否生效，未生效自动降级重试
    workflow_memory: bool = True    # 自动记忆成功的操作路径，同类任务越用越快
    grounder_url: str = ""          # 独立 Grounding 模型地址（OpenAI 兼容 http:// 或 Dexter ws://；留空=复用主模型两阶段精修）
    grounder_model: str = ""        # 独立 Grounding 模型名（如 UI-TARS-1.5-7B / qwen2.5vl:7b / gemini-3.5-flash-lite）
    grounder_refine: bool = True    # 启用局部 2x 高清放大二次精修坐标
    privacy_apps: str = "1password,keepass,bitwarden"  # 隐私遮罩应用（逗号分隔，截屏前自动涂黑）
    private_app: str = ""           # 单应用 Private 白名单（非空时仅允许查看与操作该应用，不写历史且拒绝跨应用 MCP）
    user_takeover: bool = True      # 驾驶/演练模式下，你一动鼠标键盘就停
    live_backend: str = "vad"       # vad | gemini-live | openai-realtime
    live_model: str = ""            # 留空用默认（gemini-4-live / gpt-realtime-2.1）
    stt: str = "custom"
    stt_model: str = "mimo-v2.5-asr"
    stt_base_url: str = "https://api.xiaomimimo.com/v1"
    mic_device: str = ""            # 留空=自动选择真实物理麦克风（自动排除虚拟回环）
    mic_sensitivity: str = "near"   # very_near(超近场) | near(近场推荐) | normal(标准)
    block_system_audio: bool = True # 电脑播放音频时自动屏蔽外放串音
    aec_enabled: bool = True        # 启用 WASAPI 环回自适应声学回声消除 (NLMS AEC)
    language: str = "zh"            # 语音识别语言提示
    tts: bool = True
    tts_voice: str = ""
    ptt_hotkey: str = "ctrl+win"    # 按住说话
    bar_hotkey: str = "ctrl+shift+space"  # 打开输入框
    disclosure_accepted: bool = False
    onboarding_seen: bool = False   # 是否已看过首次使用引导教程
    system_role: str = "你是我的 Windows 桌面助手，优先理解我的目标并稳妥完成任务。"
    action_rules: str = ("优先在本地已打开的应用中完成任务；确实找不到或无法完成时再使用网页。"
                        "优先通过点击可见界面操作，不要优先用命令启动应用；仅在界面入口不可用时使用 open。")
    extra: dict = field(default_factory=dict)

    # ------------------------------------------------
    @property
    def preset(self) -> Preset:
        return PRESETS.get(self.provider, PRESETS["custom"])

    def effective_model(self) -> str:
        return self.model.strip() or self.preset.model

    def effective_base_url(self) -> str:
        return (self.base_url.strip() or self.preset.base_url).rstrip("/")

    def effective_format(self) -> str:
        return self.api_format or self.preset.format

    def effective_space(self) -> str:
        if self.coord_space in ("pixels", "norm1000"):
            return self.coord_space
        fmt = self.effective_format()
        if fmt in ("gemini-cu", "openai-cu", "anthropic-cu"):
            return "pixels"  # 原生 Computer Use 适配器内部已把动作转成截图像素坐标
        if fmt == "gemini" or "gemini" in self.effective_model().lower():
            return "norm1000"
        if "qwen" in self.effective_model().lower() and "vl" in self.effective_model().lower():
            return "norm1000" if "qwen3" in self.effective_model().lower() else "pixels"
        return self.preset.space

    # ------------------------------------------------
    @classmethod
    def load(cls) -> "Settings":
        f = data_dir() / "settings.json"
        s = cls()
        if f.exists():
            try:
                raw = json.loads(f.read_text("utf-8"))
                names = {x.name for x in fields(cls)}
                for k, v in raw.items():
                    if k in names:
                        setattr(s, k, v)
            except Exception:
                pass
        return s

    def save(self) -> None:
        f = data_dir() / "settings.json"
        f.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), "utf-8")


# ---------------------------------------------------------------- API Key：凭据管理器（ctypes 直调 advapi32）

_TARGET = "Freefall/{}"


def _advapi():
    import ctypes
    from ctypes import wintypes

    class CREDENTIAL(ctypes.Structure):
        _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
                    ("Comment", wintypes.LPWSTR), ("LastWritten", wintypes.FILETIME),
                    ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                    ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
                    ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]

    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    return ctypes, CREDENTIAL, adv


def set_key(provider: str, key: str) -> None:
    ctypes, CREDENTIAL, adv = _advapi()
    target = _TARGET.format(provider)
    if not key:
        adv.CredDeleteW(target, 1, 0)
        return
    blob = key.encode("utf-16-le")
    buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
    c = CREDENTIAL()
    c.Type = 1  # CRED_TYPE_GENERIC
    c.TargetName = target
    c.UserName = provider
    c.CredentialBlobSize = len(blob)
    c.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
    c.Persist = 2  # CRED_PERSIST_LOCAL_MACHINE
    if not adv.CredWriteW(ctypes.byref(c), 0):
        raise OSError(ctypes.get_last_error(), "CredWrite 失败")


def _read_cred(provider: str) -> str:
    try:
        ctypes, CREDENTIAL, adv = _advapi()
        p = ctypes.POINTER(CREDENTIAL)()
        if not adv.CredReadW(_TARGET.format(provider), 1, 0, ctypes.byref(p)):
            return ""
        try:
            c = p.contents
            return bytes(c.CredentialBlob[:c.CredentialBlobSize]).decode("utf-16-le")
        finally:
            adv.CredFree(p)
    except Exception:
        return ""


def get_key(provider: str) -> str:
    # *-cu 共用同厂商已保存的 Key
    alias = {"openai-cu": "openai", "gemini-cu": "gemini", "anthropic-cu": "anthropic"}.get(provider)
    v = _read_cred(provider) or (_read_cred(alias) if alias else "")
    if v:
        return clean_key(v)
    p = PRESETS.get(provider)
    envs = p.env if p else {"groq": ("GROQ_API_KEY",), "custom_stt": ("FREEFALL_STT_KEY",), "grounder": ("FREEFALL_GROUNDER_KEY",)}.get(provider, ())
    for env in envs:
        if os.environ.get(env):
            return clean_key(os.environ[env])
    return ""


def has_key(provider: str) -> bool:
    return bool(get_key(provider))


def clean_key(key: str) -> str:
    """粘贴的 Key 常带空格、换行、引号、零宽字符或 'Bearer ' 前缀，统一清掉。"""
    import re
    k = re.sub(r"[\s\u200b-\u200f\u2060\ufeff]+", "", key or "")
    k = k.strip("\"'“”‘’`")
    if k.lower().startswith("bearer"):
        k = k[6:]
    return k


def mask_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 10:
        return f"{key[:2]}…（{len(key)} 位）"
    return f"{key[:4]}…{key[-4:]}（{len(key)} 位）"


def redact_secrets(text: str) -> str:
    """日志脱敏：掩码 sk-/gho_/AIza/Bearer/api_key= 等密钥形态，防止凭据落盘泄露。"""
    import re
    s = str(text or "")
    s = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9\-_.~+/=]{12,}", r"\1***", s)
    s = re.sub(r"\b(sk-|gho_|ghp_|AIza|xox[baprs]-)[A-Za-z0-9\-_]{10,}", r"\1***", s)
    s = re.sub(r"(?i)(api[_-]?key\s*[:=]\s*[\"']?)[^\s\"',;}{]{8,}", r"\1***", s)
    return s
