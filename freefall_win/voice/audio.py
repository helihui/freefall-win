"""麦克风（仅在按住说话时打开）、语音转文字、语音播报。"""
from __future__ import annotations

import io
import queue
import re
import threading
import time
import wave

import httpx
import numpy as np

from freefall_win.core.config import Settings, get_key

RATE = 16000

# 排除回环/虚拟音频/系统混音设备，确保只从真实物理麦克风拾音
_BAD_MIC = re.compile(
    r"(stereo\s*mix|立体声混音|what\s*u\s*hear|loopback|cable\s*output|vb-audio|"
    r"virtual\s*audio|virtual\s*line|todesk|电脑扬声器|声音映射器|主声音捕获|speakers)",
    re.I,
)

MIC_THRESHOLDS = {
    "very_near": 0.026,  # 超近场：需靠近麦克风清晰说话，极强抗干扰
    "near": 0.015,       # 近场（默认）：正常坐姿自然说话即可触发，过滤远处与背景音
    "normal": 0.009,     # 标准：轻声/安静环境使用
}


def list_microphones() -> list[tuple[int, str]]:
    """返回可用的真实物理麦克风列表 [(device_index, name), ...]，自动排除回环和虚拟音频。"""
    try:
        import sounddevice as sd
        devs = sd.query_devices()
        apis = {i: sd.query_hostapis(i)["name"] for i in range(len(sd.query_hostapis()))}
    except Exception:
        return []
    # 按设备名去重，优先 MME / DirectSound（自动支持 16kHz 重采样，避免 WASAPI -9997 采样率报错）
    order = {"MME": 0, "Windows DirectSound": 1, "Windows WASAPI": 2}
    picked: dict[str, tuple[int, int, str]] = {}
    for idx, d in enumerate(devs):
        if d.get("max_input_channels", 0) <= 0:
            continue
        name = str(d.get("name") or "").strip()
        if not name or _BAD_MIC.search(name):
            continue
        api = apis.get(d.get("hostapi"), "")
        if api == "Windows WDM-KS":
            continue
        rank = order.get(api, 9)
        key = name[:28].lower()  # MME 会把超过 31 字节的设备名截断，用前缀去重
        if key not in picked or rank < picked[key][0]:
            picked[key] = (rank, idx, name)
    return [(idx, name) for _r, idx, name in sorted(picked.values(), key=lambda x: (x[0], x[1]))]


def pick_mic_index(preferred: str = "") -> int | None:
    """按用户偏好挑选真实物理麦克风；留空则自动选最佳物理麦克风（绝不选回环设备）。"""
    mics = list_microphones()
    if not mics:
        return None
    if preferred:
        pref = preferred.strip().lower()
        for idx, name in mics:
            if name.lower() == pref or pref in name.lower():
                return idx
    # 优先硬件降噪麦克风（如 ASUS AI Noise-cancelling），其次系统默认物理麦
    for idx, name in mics:
        if "noise" in name.lower() or "降噪" in name:
            return idx
    return mics[0][0]


class SystemAudioMeter:
    """读取 Windows 默认扬声器实时输出峰值 (0.0~1.0)，用于屏蔽电脑外放音频串音。"""

    def __init__(self):
        self._meter = None
        self._ok = False
        try:
            import ctypes
            import comtypes
            from ctypes import POINTER, c_float, c_uint, c_void_p
            from comtypes import CLSCTX_ALL, COMMETHOD, GUID, IUnknown
            try:
                comtypes.CoInitialize()
            except OSError:
                pass

            class IAudioMeterInformation(IUnknown):
                _iid_ = GUID("{C02216F6-8C67-4B5B-9D00-D008E73E0064}")
                _methods_ = [COMMETHOD([], ctypes.HRESULT, "GetPeakValue", (["out"], POINTER(c_float), "pfPeak"))]

            class IMMDevice(IUnknown):
                _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
                _methods_ = [COMMETHOD([], ctypes.HRESULT, "Activate",
                                       (["in"], POINTER(GUID), "iid"),
                                       (["in"], c_uint, "dwClsCtx"),
                                       (["in"], c_void_p, "pActivationParams"),
                                       (["out"], POINTER(POINTER(IUnknown)), "ppInterface"))]

            class IMMDeviceEnumerator(IUnknown):
                _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
                _methods_ = [
                    COMMETHOD([], ctypes.HRESULT, "EnumAudioEndpoints"),
                    COMMETHOD([], ctypes.HRESULT, "GetDefaultAudioEndpoint",
                              (["in"], c_uint, "dataFlow"),
                              (["in"], c_uint, "role"),
                              (["out"], POINTER(POINTER(IMMDevice)), "ppEndpoint")),
                ]

            en = comtypes.CoCreateInstance(GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}"), IMMDeviceEnumerator, CLSCTX_ALL)
            dev = en.GetDefaultAudioEndpoint(0, 1)  # eRender, eMultimedia
            self._meter = dev.Activate(IAudioMeterInformation._iid_, CLSCTX_ALL, None).QueryInterface(IAudioMeterInformation)
            self._ok = True
        except Exception:
            self._ok = False

    def peak(self) -> float:
        if not self._ok or self._meter is None:
            return 0.0
        try:
            return float(self._meter.GetPeakValue())
        except Exception:
            return 0.0


def analyze_voice_frame(pcm: bytes, rate: int = RATE) -> tuple[float, float, np.ndarray]:
    """分析一帧 PCM16 音频，返回 (150-3600Hz 真实人声 RMS 0..1, 人声能量占比 0..1, 幅度谱)。
    直接按频域人声带通计算，人声零衰减，同时彻底排除 <150Hz 风扇/电源低频噪声。"""
    a = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    if a.size < 32:
        return 0.0, 0.0, np.zeros(1, dtype=np.float32)
    a = a - float(np.mean(a))
    spec = np.abs(np.fft.rfft(a * np.hanning(a.size)))
    freqs = np.fft.rfftfreq(a.size, d=1.0 / rate)
    power = spec * spec
    total = float(np.sum(power)) + 1e-12
    mask = (freqs >= 150.0) & (freqs <= 3600.0)
    voice_power = float(np.sum(power[mask]))
    voice_ratio = voice_power / total
    full_rms = float(np.sqrt(np.mean(a * a)))
    voice_rms = full_rms * float(np.sqrt(max(0.0, min(1.0, voice_ratio))))
    return voice_rms, voice_ratio, spec.astype(np.float32)


def denoise_pcm(pcm: bytes, noise_spec: np.ndarray | None = None, rate: int = RATE) -> bytes:
    """温和频谱降噪 + 自动增益归一化（AGC），显著提高收音清晰度同时保留轻声辅音。"""
    a = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    if a.size < 512:
        return pcm
    a = a - float(np.mean(a))
    # 80Hz 温和去直流与低频底噪，不损伤人声基频
    hp = np.empty_like(a)
    hp[0] = a[0]
    hp[1:] = a[1:] - 0.90 * a[:-1]
    # 仅保留高通与原信号混合（避免过度衰减低频人声厚度）
    hp = 0.65 * a + 0.35 * hp
    win_len, hop = 512, 256
    win = np.hanning(win_len).astype(np.float32)
    pad = (hop - (hp.size - win_len) % hop) % hop
    sig = np.pad(hp, (0, pad))
    n_frames = 1 + (sig.size - win_len) // hop
    if n_frames <= 1:
        return pcm
    frames = np.lib.stride_tricks.as_strided(
        sig, shape=(n_frames, win_len), strides=(sig.strides[0] * hop, sig.strides[0])
    ) * win
    stft = np.fft.rfft(frames, axis=1)
    mag = np.abs(stft)
    phase = np.angle(stft)
    if noise_spec is not None and noise_spec.size == mag.shape[1]:
        noise = noise_spec.reshape(1, -1) * 1.15
    else:
        noise = np.percentile(mag, 15, axis=0, keepdims=True) * 1.2
    # 温和谱减（最低增益 0.25，防止抹糊轻声字词）
    snr = np.maximum(mag - noise, 0.0) / (mag + 1e-8)
    gain = np.maximum(0.25, snr)
    freqs = np.fft.rfftfreq(win_len, d=1.0 / rate)
    band = np.where((freqs >= 90) & (freqs <= 7500), 1.0, 0.3).reshape(1, -1)
    clean_stft = (mag * gain * band) * np.exp(1j * phase)
    clean_frames = np.fft.irfft(clean_stft, axis=1) * win
    out = np.zeros(sig.size, dtype=np.float32)
    norm = np.zeros(sig.size, dtype=np.float32)
    w2 = win * win
    for i in range(n_frames):
        s0 = i * hop
        out[s0:s0 + win_len] += clean_frames[i]
        norm[s0:s0 + win_len] += w2
    out = (out / np.maximum(norm, 1e-6))[:hp.size]
    # 自动增益（AGC）：把轻声人声拉到清晰响度（目标 RMS ~0.14，上限 6 倍放大，软限幅防削波）
    rms = float(np.sqrt(np.mean(out * out))) + 1e-8
    peak = float(np.max(np.abs(out))) + 1e-8
    gain_agc = min(6.0, 0.14 / rms, 0.90 / peak)
    if gain_agc > 1.05:
        out = np.tanh(out * gain_agc * 1.05) / np.tanh(1.05)
    out = np.clip(out, -1.0, 1.0)
    return (out * 32767.0).astype(np.int16).tobytes()


def resample_pcm16(pcm: bytes, src_rate: int, dst_rate: int) -> bytes:
    """将单声道 PCM16 从 src_rate 线性重采样到 dst_rate。"""
    if src_rate == dst_rate or not pcm:
        return pcm
    a = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    if a.size < 2:
        return pcm
    n_out = max(1, int(round(a.size * dst_rate / src_rate)))
    x_old = np.linspace(0.0, 1.0, a.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, n_out, endpoint=False)
    out = np.interp(x_new, x_old, a)
    return np.clip(out, -32768, 32767).astype(np.int16).tobytes()


def open_mic_stream(device_name: str, target_rate: int, block_ms: int, on_pcm):
    """打开真实物理麦克风流；若设备不支持 target_rate（如 WASAPI 仅支持 48kHz），
    自动改用设备原生采样率并实时重采样到 target_rate，确保永不报 -9997。"""
    import sounddevice as sd
    dev = pick_mic_index(device_name)

    def _open(rate: int):
        bs = max(160, int(rate * block_ms / 1000))

        def cb(indata, frames, t, status):
            b = bytes(indata)
            if rate != target_rate:
                b = resample_pcm16(b, rate, target_rate)
            on_pcm(b)

        st = sd.RawInputStream(device=dev, samplerate=rate, channels=1, dtype="int16", blocksize=bs, callback=cb)
        st.start()
        return st

    try:
        return _open(target_rate)
    except Exception:
        info = sd.query_devices(dev, "input") if dev is not None else sd.query_devices(kind="input")
        native = int(round(info.get("default_samplerate") or 48000))
        if native != target_rate:
            return _open(native)
        raise


class Recorder:
    def __init__(self, device_name: str = ""):
        self.device_name = device_name
        self.stream = None
        self.chunks: list[bytes] = []
        self.level = 0.0
        self.error = ""

    def start(self, device_name: str | None = None) -> bool:
        if device_name is not None:
            self.device_name = device_name
        self.chunks = []
        self.level = 0.0
        self.error = ""

        def on_pcm(b: bytes):
            self.chunks.append(b)
            v_rms, _ratio, _spec = analyze_voice_frame(b, RATE)
            self.level = 0.6 * self.level + 0.4 * min(1.0, v_rms * 14)

        try:
            self.stream = open_mic_stream(self.device_name, RATE, 50, on_pcm)
            return True
        except Exception as e:  # noqa: BLE001
            self.error = f"麦克风打不开：{e}"
            self.stream = None
            return False

    def stop(self) -> bytes:
        if self.stream is not None:
            try:
                time.sleep(0.12)  # 收尾音
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass
            self.stream = None
        self.level = 0.0
        return b"".join(self.chunks)


def pcm_to_wav(pcm: bytes, rate: int = RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def trim_silence(pcm: bytes, rate: int = RATE) -> bytes:
    a = np.frombuffer(pcm, dtype=np.int16)
    if a.size == 0:
        return pcm
    win = rate // 50
    n = a.size // win
    if n == 0:
        return pcm
    e = np.abs(a[: n * win].reshape(n, win)).mean(axis=1)
    thr = max(250.0, float(np.percentile(e, 20)) * 2.5)
    idx = np.where(e > thr)[0]
    if idx.size == 0:
        return b""
    s = max(0, idx[0] - 10) * win
    t = min(n, idx[-1] + 15) * win
    return a[s:t].tobytes()


# ---------------------------------------------------------------- STT

class STTError(RuntimeError):
    pass


_HALLUCINATIONS = re.compile(r"^(谢谢观看|字幕由.*|请不吝点赞.*|thank you\.?|thanks for watching\.?|you)$", re.I)


def _pick_stt(s: Settings) -> str:
    if s.stt != "auto":
        return s.stt
    if s.provider == "openai" and get_key("openai"):
        return "openai"
    if s.provider == "gemini" and get_key("gemini"):
        return "gemini"
    for p in ("openai", "groq", "gemini"):
        if get_key(p):
            return p
    from freefall_win.voice import sherpa_asr
    if sherpa_asr.is_ready():
        return "sherpa"
    return "local"


def _transcribe_chat_audio(base: str, model: str, key: str, wav_bytes: bytes, language: str) -> str:
    """走 OpenAI 兼容 /chat/completions + input_audio（小米 MiMo-V2.5-ASR、Qwen-Audio、GPT-4o-audio 等）。"""
    import base64
    from freefall_win.providers.llm import client_for
    b64 = base64.b64encode(wav_bytes).decode("ascii")
    is_mimo = "mimo" in model.lower() or "xiaomimimo" in base.lower()
    audio_part = (
        {"type": "input_audio", "input_audio": {"data": f"data:audio/wav;base64,{b64}"}}
        if is_mimo else
        {"type": "input_audio", "input_audio": {"data": b64, "format": "wav"}}
    )
    content: list[dict] = [audio_part]
    if not is_mimo:
        content.append({"type": "text", "text": "请逐字转写这段语音，只输出听到的文字，不要解释。"})
    body: dict = {"model": model, "messages": [{"role": "user", "content": content}]}
    if is_mimo:
        body["asr_options"] = {"language": language or "auto"}
    headers = {"authorization": f"Bearer {key}", "api-key": key, "content-type": "application/json"}
    r = client_for(base).post(f"{base}/chat/completions", headers=headers, json=body, timeout=30)
    if r.status_code >= 400:
        raise STTError(f"语音识别失败 HTTP {r.status_code}: {r.text[:200]}")
    data = r.json()
    msg = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    if isinstance(msg, list):
        msg = "".join(p.get("text", "") for p in msg if isinstance(p, dict))
    return str(msg).strip()


def transcribe(pcm: bytes, s: Settings, *, denoise: bool = True) -> str:
    pcm = trim_silence(pcm)
    if len(pcm) < RATE * 2 * 0.25:  # 少于 0.25 秒
        return ""
    if denoise:
        pcm = denoise_pcm(pcm, rate=RATE)
    kind = _pick_stt(s)
    if kind in ("openai", "groq", "custom"):
        from freefall_win.providers.llm import client_for
        base = {"openai": "https://api.openai.com/v1", "groq": "https://api.groq.com/openai/v1"}.get(kind, s.stt_base_url.rstrip("/"))
        model = s.stt_model or {"openai": "gpt-4o-mini-transcribe", "groq": "whisper-large-v3-turbo"}.get(kind, "whisper-1")
        key = {"openai": get_key("openai"), "groq": get_key("groq")}.get(kind) or (
            get_key("custom_stt") or get_key(s.provider) if kind == "custom" else "")
        if not key:
            raise STTError(f"语音识别需要 {kind} 的 API Key（设置 > 语音）")
        if not base:
            raise STTError("自定义语音识别需要填写识别地址（设置 > 语音）")
        wav_bytes = pcm_to_wav(pcm)
        # 小米 MiMo / 多模态音频模型直接走 /chat/completions + input_audio
        if kind == "custom" and any(k in (model + " " + base).lower() for k in ("mimo", "xiaomimimo", "qwen-audio", "omni", "audio-preview")):
            text = _transcribe_chat_audio(base, model, key, wav_bytes, s.language)
        else:
            data = {"model": model, "response_format": "json"}
            if s.language:
                data["language"] = s.language
            if s.language == "zh":
                data["prompt"] = "以下是普通话的句子，使用简体中文。"
            r = client_for(base).post(
                f"{base}/audio/transcriptions",
                headers={"authorization": f"Bearer {key}", "api-key": key},
                data=data,
                files={"file": ("audio.wav", wav_bytes, "audio/wav")},
                timeout=30,
            )
            if r.status_code in (404, 405) and kind == "custom":
                # 服务端没有 /audio/transcriptions，自动回退到 /chat/completions + input_audio
                text = _transcribe_chat_audio(base, model, key, wav_bytes, s.language)
            elif r.status_code >= 400:
                raise STTError(f"语音识别失败 HTTP {r.status_code}: {r.text[:160]}")
            else:
                text = (r.json().get("text") or "").strip()
    elif kind == "gemini":
        import base64
        key = get_key("gemini")
        if not key:
            raise STTError("语音识别需要 Gemini 的 API Key")
        model = s.stt_model or "gemini-3.5-flash-lite"
        payload = {"contents": [{"role": "user", "parts": [
            {"inline_data": {"mime_type": "audio/wav", "data": base64.b64encode(pcm_to_wav(pcm)).decode()}},
            {"text": "Transcribe this audio verbatim in its original language (Chinese in Simplified characters). "
                     "Return only the spoken words, or an empty string if there is no speech."}]}],
            "generationConfig": {"temperature": 0.0, "maxOutputTokens": 300}}
        r = httpx.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                       headers={"x-goog-api-key": key}, json=payload, timeout=30)
        if r.status_code >= 400:
            raise STTError(f"语音识别失败 HTTP {r.status_code}")
        text = "".join(p.get("text", "") for c in r.json().get("candidates", [])
                       for p in c.get("content", {}).get("parts", []) if not p.get("thought")).strip()
    elif kind == "sherpa":
        from freefall_win.voice import sherpa_asr
        try:
            text = sherpa_asr.transcribe_pcm(pcm, RATE, s.language or "auto")
        except Exception as e:  # noqa: BLE001
            raise STTError(str(e)) from e
    else:
        text = _local_whisper(pcm, s)
    text = text.strip().strip("。.").strip()
    return "" if _HALLUCINATIONS.match(text) else text


_whisper = None
_whisper_lock = threading.Lock()


def _local_whisper(pcm: bytes, s: Settings) -> str:
    global _whisper
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        raise STTError("没有可用的语音识别：请在设置里填写 OpenAI/Groq/Gemini Key，或 pip install faster-whisper 使用离线识别")
    with _whisper_lock:
        if _whisper is None:
            _whisper = WhisperModel(s.stt_model or "small", device="auto", compute_type="int8")
    audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768
    segs, _info = _whisper.transcribe(audio, language=s.language or None, beam_size=1, vad_filter=True,
                                      initial_prompt="以下是普通话的句子。" if s.language == "zh" else None)
    return "".join(seg.text for seg in segs)


# ---------------------------------------------------------------- TTS（Windows SAPI，离线）

class Speaker:
    def __init__(self):
        self.q: queue.Queue = queue.Queue()
        self.enabled = True
        self.voice_pref = ""
        self.speaking = False
        self.last_spoke_at = 0.0
        self._purge = threading.Event()
        threading.Thread(target=self._loop, daemon=True, name="tts").start()

    def _loop(self):
        try:
            import pythoncom
            import win32com.client
            pythoncom.CoInitialize()
            v = win32com.client.Dispatch("SAPI.SpVoice")
            voices = [v.GetVoices().Item(i) for i in range(v.GetVoices().Count)]
        except Exception:
            return
        self._voice = v
        while True:
            text = self.q.get()
            if text is None:
                self._purge.clear()
                try:
                    v.Speak("", 3)  # SVSFPurgeBeforeSpeak | Async
                except Exception:
                    pass
                continue
            try:
                zh = bool(re.search(r"[\u4e00-\u9fff]", text))
                want = self.voice_pref.lower()
                pick = None
                for vo in voices:
                    d = vo.GetDescription().lower()
                    if want and want in d:
                        pick = vo
                        break
                    if pick is None and (("chinese" in d or "中文" in d or "huihui" in d or "xiaoxiao" in d or "yaoyao" in d or "kangkang" in d) == zh):
                        pick = vo
                if pick is not None:
                    v.Voice = pick
                v.Rate = 1
                self.speaking = True
                try:
                    v.Speak(text, 1)  # 异步
                    while not v.WaitUntilDone(50):
                        if self._purge.is_set():
                            v.Speak("", 3)
                            break
                finally:
                    self.speaking = False
                    self.last_spoke_at = time.monotonic()
            except Exception:
                pass

    def say(self, text: str) -> None:
        if self.enabled and text:
            self.q.put(text)

    def stop(self) -> None:
        self._purge.set()
        while not self.q.empty():
            try:
                self.q.get_nowait()
            except queue.Empty:
                break
        self.q.put(None)
