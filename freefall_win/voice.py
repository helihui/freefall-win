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

from .config import Settings, get_key

RATE = 16000


class Recorder:
    def __init__(self):
        self.stream = None
        self.chunks: list[bytes] = []
        self.level = 0.0
        self.error = ""

    def start(self) -> bool:
        import sounddevice as sd
        self.chunks = []
        self.level = 0.0
        self.error = ""

        def cb(indata, frames, t, status):
            self.chunks.append(bytes(indata))
            a = np.frombuffer(indata, dtype=np.int16).astype(np.float32)
            rms = float(np.sqrt(np.mean(a * a))) / 32768 if a.size else 0.0
            self.level = 0.6 * self.level + 0.4 * min(1.0, rms * 12)

        try:
            self.stream = sd.RawInputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=800, callback=cb)
            self.stream.start()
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
    return "local"


def transcribe(pcm: bytes, s: Settings) -> str:
    pcm = trim_silence(pcm)
    if len(pcm) < RATE * 2 * 0.25:  # 少于 0.25 秒
        return ""
    kind = _pick_stt(s)
    if kind in ("openai", "groq", "custom"):
        base = {"openai": "https://api.openai.com/v1", "groq": "https://api.groq.com/openai/v1"}.get(kind, s.stt_base_url.rstrip("/"))
        model = s.stt_model or {"openai": "gpt-4o-mini-transcribe", "groq": "whisper-large-v3-turbo"}.get(kind, "whisper-1")
        key = {"openai": get_key("openai"), "groq": get_key("groq")}.get(kind) or (
            get_key("custom_stt") or get_key(s.provider) if kind == "custom" else "")
        if not key:
            raise STTError(f"语音识别需要 {kind} 的 API Key（设置 > 语音）")
        data = {"model": model, "response_format": "json"}
        if s.language:
            data["language"] = s.language
        if s.language == "zh":
            data["prompt"] = "以下是普通话的句子，使用简体中文。"
        r = httpx.post(f"{base}/audio/transcriptions", headers={"authorization": f"Bearer {key}"}, data=data,
                       files={"file": ("audio.wav", pcm_to_wav(pcm), "audio/wav")}, timeout=30)
        if r.status_code >= 400:
            raise STTError(f"语音识别失败 HTTP {r.status_code}: {r.text[:160]}")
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
                v.Speak(text, 1)  # 异步
                while not v.WaitUntilDone(50):
                    if self._purge.is_set():
                        v.Speak("", 3)
                        break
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
