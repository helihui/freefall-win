"""Live 实时模式（接近 OpenAI Skydive 的全双工语音+看屏体验）：

1. vad             : 免热键持续聆听（兼容任意模型：Meta Muse / OpenAI / Gemini / Claude / 自定义 API / Ollama）
2. gemini-live     : Gemini Live WebSocket 全双工（实时 16kHz 语音输入 + 持续屏幕帧 + 原生工具调用 + 24kHz 语音直出）
3. openai-realtime : OpenAI Realtime WebSocket 全双工（实时 24kHz 语音输入 + 屏幕帧 + 原生工具调用 + 24kHz 语音直出）
"""
from __future__ import annotations

import asyncio
import base64
import json
import queue
import re
import ssl
import threading
import time
from typing import Callable

import certifi
import numpy as np

from freefall_win.desktop import capture
from freefall_win.desktop import uia
from freefall_win.desktop import win32
from freefall_win.agent.loop import Agent
from freefall_win.core.config import Settings, get_key
from freefall_win.agent.intent_fast import merge_utterances
from freefall_win.voice.audio import (MIC_THRESHOLDS, RATE, Speaker, STTError, SystemAudioMeter,
                    analyze_voice_frame, denoise_pcm, open_mic_stream, transcribe)

LIVE_SYSTEM = (
    "You are Freefall Live, a real-time voice and screen assistant on Windows (like OpenAI Skydive). "
    "You hear the user continuously and see their screen as frames arrive. Keep spoken replies brief and in the user's language.\n"
    "CRITICAL ROUTING RULE:\n"
    "- For ANY multi-step task, opening a website and typing/submitting (e.g. 'open chatgpt.com and type ...'), "
    "or anything requiring accurate UI/Web visual inspection, login handling, or confirmation: "
    "ALWAYS call `task(text)` directly so the full SoM Vision + UIA + Web DOM planner handles it end-to-end.\n"
    "- Use `act(lines)` ONLY for instant 1-step micro-actions (e.g. scroll, press enter, pause, switch tab).\n"
    "Tools:\n"
    "- task(text): delegate desktop/web workflows to the full precision Vision+DOM+UIA planner (handles logins & multi-step automatically).\n"
    "- act(lines): run instant 1-step commands, e.g. web open \"https://chatgpt.com\", press ctrl+l, click @\"Search\", type \"hello\", press enter.\n"
    "- find(target): locate visible UI/Web elements.\n"
    "- say(text): display a short bubble on screen."
)

LIVE_TOOLS = [
    {
        "name": "task",
        "description": "ALWAYS use this for opening websites + typing/submitting, multi-step jobs, login walls, or accurate visual UI work.",
        "parameters": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
    },
    {
        "name": "act",
        "description": "Run instant 1-step commands ONLY (web open \"url\", press ctrl+l, scroll, press enter). Prefer task() for multi-step.",
        "parameters": {
            "type": "object",
            "properties": {"lines": {"type": "array", "items": {"type": "string"}}},
            "required": ["lines"],
        },
    },
    {
        "name": "find",
        "description": "Find visible UI or Web DOM elements on the active window/tab.",
        "parameters": {"type": "object", "properties": {"target": {"type": "string"}}, "required": ["target"]},
    },
    {
        "name": "say",
        "description": "Show a short status bubble on screen.",
        "parameters": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
    },
]

_AT_REF = re.compile(r'@(?:"([^"]+)"|\'([^\']+)\')')
_STOP_WORDS = re.compile(
    r"^(?:停|停下|停止|别动|别点了|先停|暂停|取消|算了|不要了|打住|stop|cancel|abort|wait|pause)[。！!.,，\s]*$",
    re.I,
)
# 无意义语气词、拟声词、单字感叹词（及其叠词）：不触发打断，也不作为任务发送给模型
_FILLER_WORDS = re.compile(
    r"^(?:(?:嗯|啊|哦|喔|噢|呃|额|诶|哎|唉|哇|呀|哈|呵|嘿|喂|咳|嘶|唔|呐|嘛|啦|呢|吧|么|哟|呦|咦|哼|啧|呸|em+)+|"
    r"嗯哼|啊哈|哦哦|哎呀|哎哟|我的天|天哪|好吧|行吧|好的吧|没事|没事儿|没什么|随便|哈哈+|呵呵+|嘿嘿+|"
    r"(?:uh+|um+|erm+|hmm+|hm+|ah+|oh+|eh+|mm+|mhm|huh|wow|oops|yeah|yep|nope|okay|ok|well|haha+)+)"
    r"[。！!？?.,，~～…\s]*$",
    re.I,
)


def is_stop_command(text: str) -> bool:
    return bool(_STOP_WORDS.match((text or "").strip()))


def is_filler_speech(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return True
    # 去掉所有中英文标点、破折号、横杠、符号和空白后为空（如“—”“--”“…”）
    stripped = re.sub(r"[\s，。！？、,.!?;；:：~～…—–\-－_\"'“”‘’()（）\[\]【】]+", "", t)
    if not stripped:
        return True
    return bool(_FILLER_WORDS.match(t))


_EL_SYNONYMS = {
    "地址栏": ("地址", "address", "omnibox", "url", "search bar", "搜索栏"),
    "address bar": ("地址", "address", "omnibox", "url"),
    "搜索框": ("搜索", "search", "query", "find"),
    "输入框": ("输入", "input", "edit", "textbox", "prompt", "message"),
    "发送": ("send", "submit", "提交"),
}


def find_element(query: str, elements: list[uia.Element]) -> uia.Element | None:
    """在 UIA 元素表中按名称/角色模糊查找最匹配的控件（支持常见中英文控件名同义词）。"""
    q = query.strip().lower()
    if not q or not elements:
        return None
    best = None
    best_score = 0
    tokens = [t for t in re.split(r"[\s,，]+", q) if t]
    syns = _EL_SYNONYMS.get(q, ())
    for e in elements:
        name = e.name.lower()
        role = e.role.lower()
        hay = f"{name} {role}"
        if name == q:
            return e
        score = 0
        if q in name:
            score = 90 - min(40, abs(len(name) - len(q)))
        elif name and name in q:
            score = 70
        elif syns and any(s in hay for s in syns):
            score = 65
        elif tokens:
            hits = sum(1 for t in tokens if t in hay)
            if hits:
                score = int(60 * hits / len(tokens))
        if score > best_score:
            best_score = score
            best = e
    return best if best_score >= 30 else None


def resolve_live_lines(lines: list[str], elements: list[uia.Element], frame: capture.Frame | None) -> list[str]:
    """把 Live 模型写的 `click @"搜索"` 解析为 `press #N` 或截图像素坐标；地址栏找不到时自动降级 Ctrl+L。"""
    out = []
    for line in lines:
        m = _AT_REF.search(line)
        if not m:
            out.append(line)
            continue
        target = m.group(1) or m.group(2) or ""
        el = find_element(target, elements)
        if el is None:
            low_t = target.lower()
            if any(k in low_t for k in ("地址", "address", "url", "omnibox")):
                out.append("press ctrl+l")
                continue
            out.append(f'say "未找到控件：{target}"')
            break  # 找不到目标控件时停止后续依赖焦点的输入/回车，避免在桌面乱打字
        low = line.strip().lower()
        if low.startswith("click ") and frame is not None:
            out.append(f"press #{el.id}")
        elif frame is not None:
            px = frame.from_screen(*el.center)
            if px is not None:
                out.append(_AT_REF.sub(f"{px[0]} {px[1]}", line, count=1))
            else:
                out.append(f"press #{el.id}")
        else:
            out.append(f"press #{el.id}")
    return out


def _execute_tool(name: str, args: dict, agent: Agent) -> dict:
    """统一执行 Live 模型的工具调用，所有动作都走 Agent 的安全门和模式。"""
    if name == "say":
        txt = str(args.get("text", "")).strip()
        if txt:
            agent.emit("say", {"text": txt})
        return {"ok": True}
    if name == "task":
        txt = str(args.get("text", "")).strip()
        if not txt:
            return {"ok": False, "error": "empty task"}
        ok = agent.submit(txt)
        return {"ok": ok, "status": "started" if ok else "agent busy"}
    if name == "find":
        q = str(args.get("target", ""))
        ob = agent.observe()
        el = find_element(q, ob.elements)
        web = agent._web_state[:700] if agent._web_state else ""
        if el is None:
            return {"found": False, "app": ob.app, "title": ob.title,
                    "available_ui": [f"#{e.id} {e.role} {e.name}" for e in ob.elements[:20]],
                    "web_state": web}
        return {"found": True, "id": f"#{el.id}", "role": el.role, "name": el.name, "web_state": web}
    if name == "act":
        raw_lines = args.get("lines") or []
        if isinstance(raw_lines, str):
            raw_lines = [raw_lines]
        ob = agent.observe()
        resolved = resolve_live_lines([str(x) for x in raw_lines], ob.elements, ob.frame)
        results = agent.run_lines(resolved, task="live")
        # 执行后回传最新窗口与 UIA/Web 状态，让 Realtime 模型实时看清结果
        ob2 = agent.observe()
        return {
            "ok": all(r["status"] == "ok" for r in results),
            "results": results,
            "app": ob2.app,
            "title": ob2.title,
            "ui_elements": [f"#{e.id} {e.role} {e.name}" for e in ob2.elements[:15]],
            "web_state": agent._web_state[:700] if agent._web_state else "",
        }
    return {"ok": False, "error": f"unknown tool {name}"}


# ============================================================================
# 音频播放器（用于 Gemini Live / OpenAI Realtime 直出的 24kHz PCM 语音）
# ============================================================================

class _AudioOut:
    def __init__(self, rate: int = 24000):
        self.rate = rate
        self._q: queue.Queue[bytes | None] = queue.Queue()
        self._stop = threading.Event()
        self._stream = None
        self.playing = False

    def start(self):
        import sounddevice as sd
        self._stop.clear()
        self._stream = sd.RawOutputStream(samplerate=self.rate, channels=1, dtype="int16", blocksize=1200)
        self._stream.start()
        threading.Thread(target=self._loop, daemon=True, name="live-audio-out").start()

    def _loop(self):
        while not self._stop.is_set():
            try:
                chunk = self._q.get(timeout=0.1)
            except queue.Empty:
                self.playing = False
                continue
            if chunk is None:
                continue
            self.playing = True
            try:
                if self._stream:
                    self._stream.write(chunk)
            except Exception:
                pass

    def push(self, pcm: bytes):
        if pcm and not self._stop.is_set():
            self._q.put(pcm)

    def clear(self):
        while not self._q.empty():
            try:
                self._q.get_nowait()
            except queue.Empty:
                break

    def stop(self):
        self._stop.set()
        self.clear()
        if self._stream:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None


# ============================================================================
# 1. 免热键持续聆听（VAD）——兼容任意模型（含 Meta Muse / 自定义 API / Ollama）
# ============================================================================

class VADLiveSession:
    """持续监听真实物理麦克风：
    - 仅接收真实物理麦克风（自动排除立体声混音/虚拟音频）
    - 监测电脑扬声器电平 + 软件自身 TTS 状态，彻底屏蔽电脑外放与自激
    - 300-3400Hz 人声带通 + 近场距离门槛 + 连续 150ms 人声确认，只听近处清晰人声
    - 发送识别前先做频谱降噪"""

    def __init__(self, settings: Settings, agent: Agent, on_transcript: Callable[[str], None],
                 speaker: Speaker | None = None):
        self.s = settings
        self.agent = agent
        self.on_transcript = on_transcript
        self.speaker = speaker
        self._stop = threading.Event()
        self._stream = None
        self.level = 0.0
        self.active = False

    def start(self) -> None:
        if self.active:
            return
        self._stop.clear()
        self.active = True
        threading.Thread(target=self._run, daemon=True, name="live-vad").start()

    def stop(self) -> None:
        self._stop.set()
        self.active = False
        self.level = 0.0
        if self._stream:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    def _run(self) -> None:
        q: queue.Queue[bytes] = queue.Queue()

        try:
            self._stream = open_mic_stream(self.s.mic_device, RATE, 50, q.put)
        except Exception as e:  # noqa: BLE001
            self.agent.emit("error", {"text": f"持续聆听无法打开麦克风：{e}"})
            self.active = False
            return

        meter = SystemAudioMeter() if self.s.block_system_audio else None
        aec = None
        if self.s.aec_enabled:
            from freefall_win.voice.aec import AdaptiveAEC
            aec = AdaptiveAEC(RATE, use_loopback=True)
            if not aec.start():
                aec = None
        base_thr = MIC_THRESHOLDS.get(self.s.mic_sensitivity, MIC_THRESHOLDS["near"])
        aec_tag = " + AEC回声消除" if aec else ""
        self.agent.emit("state", {"state": "listening", "text": f"近场聆听中（已开启降噪{aec_tag}）"})
        noise_floor = 0.012
        speaking = False
        speech_buf: list[bytes] = []
        pre_buf: list[bytes] = []
        hit_streak = 0
        silence_chunks = 0

        # 输入法式 2.0 秒整句合并缓冲区（本地规则极速合并，0 LLM 延迟）
        buf_lock = threading.Lock()
        pending_parts: list[str] = []
        last_speech_end = 0.0
        inflight_stt = 0
        MERGE_WINDOW_S = 2.0

        def _flush_if_ready():
            nonlocal pending_parts
            with buf_lock:
                if not pending_parts or speaking or inflight_stt > 0:
                    return
                if time.monotonic() - last_speech_end < MERGE_WINDOW_S:
                    return
                merged = merge_utterances(pending_parts)
                pending_parts = []
            if merged:
                self.on_transcript(merged)

        def _stt_worker(pcm_raw: bytes, ended_at: float):
            nonlocal inflight_stt, last_speech_end
            try:
                clean = denoise_pcm(pcm_raw, rate=RATE)
                text = transcribe(clean, self.s, denoise=False)
                if not text or is_filler_speech(text):
                    with buf_lock:
                        if not pending_parts and not self.agent.busy and not speaking:
                            self.agent.emit("state", {"state": "listening", "text": "近场聆听中…"})
                    return
                if is_stop_command(text):
                    with buf_lock:
                        pending_parts.clear()
                    self.agent.cancel("已按语音停止")
                    self.agent.emit("state", {"state": "paused", "text": "已停止，继续聆听…"})
                    return
                with buf_lock:
                    pending_parts.append(text)
                    last_speech_end = max(last_speech_end, ended_at)
                    preview = merge_utterances(pending_parts)
                # 像输入法上屏前预览一样实时展示已组合的内容
                self.agent.emit("state", {"state": "listening", "text": f"🎙 {preview}…"})
            except STTError as e:
                self.agent.emit("error", {"text": str(e)})
            except Exception as e:  # noqa: BLE001
                self.agent.emit("error", {"text": f"识别出错：{e}"})
            finally:
                with buf_lock:
                    inflight_stt -= 1

        try:
            while not self._stop.is_set():
                try:
                    chunk = q.get(timeout=0.08)
                except queue.Empty:
                    _flush_if_ready()
                    continue

                if aec is not None:
                    chunk = aec.process_frame(chunk)

                tts_busy = bool(self.speaker and (self.speaker.speaking or time.monotonic() - self.speaker.last_spoke_at < 0.45))
                sys_peak = max(meter.peak() if meter is not None else 0.0, aec.ref_peak if aec is not None else 0.0)
                v_rms, v_ratio, _spec = analyze_voice_frame(chunk, RATE)
                self.level = 0.6 * self.level + 0.4 * min(1.0, v_rms * 14)

                thr = max(base_thr, noise_floor * 2.5)
                if self.s.block_system_audio and sys_peak > 0.025:
                    factor = (1.35, 0.07) if aec is not None else (1.8, 0.14)
                    thr = max(thr, base_thr * factor[0] + sys_peak * factor[1])
                if tts_busy:
                    thr = max(thr, base_thr * (1.45 if aec is not None else 1.8))

                is_near_voice = (v_rms > thr) and (v_ratio >= 0.35)

                if not speaking:
                    pre_buf.append(chunk)
                    if len(pre_buf) > 8:  # 保留 400ms 开头
                        pre_buf.pop(0)
                    if is_near_voice:
                        hit_streak += 1
                        if hit_streak >= 2:  # 连续 100ms 近场人声立即接续收音
                            if self.speaker and self.speaker.speaking:
                                self.speaker.stop()
                            speaking = True
                            speech_buf = list(pre_buf)
                            silence_chunks = 0
                            hit_streak = 0
                            with buf_lock:
                                preview = merge_utterances(pending_parts) if pending_parts else ""
                            if not self.agent.busy:
                                self.agent.prefetch()
                                self.agent.emit("state", {
                                    "state": "listening",
                                    "text": f"🎙 {preview}（继续听…）" if preview else "正在听你说话…",
                                })
                    else:
                        hit_streak = 0
                        if sys_peak <= 0.025 and not tts_busy:
                            noise_floor = 0.96 * noise_floor + 0.04 * v_rms
                        _flush_if_ready()
                else:
                    speech_buf.append(chunk)
                    if v_rms > thr * 0.55 and v_ratio >= 0.28:
                        silence_chunks = 0
                    else:
                        silence_chunks += 1
                    # 停顿 550ms 送后台非阻塞转写，随后继续等 2.0s 看用户是否接着说下一段
                    if silence_chunks >= 11 or len(speech_buf) >= 360:
                        pcm = b"".join(speech_buf)
                        speaking = False
                        speech_buf = []
                        silence_chunks = 0
                        ended_at = time.monotonic()
                        if len(pcm) >= RATE * 2 * 0.30:
                            with buf_lock:
                                inflight_stt += 1
                                last_speech_end = ended_at
                            threading.Thread(target=_stt_worker, args=(pcm, ended_at), daemon=True).start()
        finally:
            if aec is not None:
                aec.stop()
            self.stop()


# ============================================================================
# 2. Gemini Live WebSocket 全双工（实时语音 + 持续屏幕帧 + 工具调用）
# ============================================================================

class GeminiLiveSession:
    DEFAULT_MODEL = "gemini-4-live"

    def __init__(self, settings: Settings, agent: Agent):
        self.s = settings
        self.agent = agent
        self._stop = threading.Event()
        self.active = False
        self.level = 0.0

    def start(self) -> None:
        if self.active:
            return
        self._stop.clear()
        self.active = True
        threading.Thread(target=lambda: asyncio.run(self._run()), daemon=True, name="gemini-live").start()

    def stop(self) -> None:
        self._stop.set()
        self.active = False
        self.level = 0.0

    async def _run(self) -> None:
        from websockets.asyncio.client import connect
        import sounddevice as sd

        key = get_key("gemini")
        if not key:
            self.agent.emit("error", {"text": "Gemini Live 需要 Gemini API Key"})
            self.active = False
            return
        model = (self.s.live_model or self.DEFAULT_MODEL).removeprefix("models/")
        url = f"wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent?key={key}"
        out = _AudioOut(24000)
        screen = capture.ScreenStream(max_edge=1024, fps=1.0)
        mic_q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=32)
        loop = asyncio.get_running_loop()
        meter = SystemAudioMeter() if self.s.block_system_audio else None
        base_thr = MIC_THRESHOLDS.get(self.s.mic_sensitivity, MIC_THRESHOLDS["near"])
        gate_hold = [0.0]

        def mic_cb(b: bytes):
            v_rms, v_ratio, _ = analyze_voice_frame(b, 16000)
            self.level = 0.6 * self.level + 0.4 * min(1.0, v_rms * 12)
            sys_peak = meter.peak() if meter is not None else 0.0
            thr = base_thr * (2.2 if (self.s.block_system_audio and sys_peak > 0.015) else 1.0)
            now = time.monotonic()
            if v_rms > thr and v_ratio >= 0.40:
                gate_hold[0] = now + 0.6
            if not out.playing:
                payload = b if now <= gate_hold[0] else (b"\x00" * len(b))
                loop.call_soon_threadsafe(lambda p=payload: mic_q.put_nowait(p) if not mic_q.full() else None)

        mic = None
        try:
            self.agent.emit("state", {"state": "thinking", "text": f"正在连接 Gemini Live ({model})…"})
            async with connect(url, ssl=ssl.create_default_context(cafile=certifi.where()), max_size=16 << 20) as ws:
                setup = {
                    "setup": {
                        "model": f"models/{model}",
                        "generationConfig": {"responseModalities": ["AUDIO"]},
                        "systemInstruction": {"parts": [{"text": LIVE_SYSTEM}]},
                        "tools": [{"functionDeclarations": LIVE_TOOLS}],
                    }
                }
                await ws.send(json.dumps(setup))
                await asyncio.wait_for(ws.recv(), timeout=15)  # setupComplete
                out.start()
                screen.start()
                mic = open_mic_stream(self.s.mic_device, 16000, 100, mic_cb)
                self.agent.emit("state", {"state": "listening", "text": "Gemini Live 已连接，直接说话"})

                async def send_audio():
                    while not self._stop.is_set():
                        try:
                            pcm = await asyncio.wait_for(mic_q.get(), timeout=0.2)
                            await ws.send(json.dumps({
                                "realtimeInput": {"mediaChunks": [{"mimeType": "audio/pcm;rate=16000", "data": base64.b64encode(pcm).decode()}]}
                            }))
                        except asyncio.TimeoutError:
                            continue

                async def send_screen():
                    last_t = 0.0
                    while not self._stop.is_set():
                        f = screen.latest(max_age=2.0)
                        if f is not None and f.t > last_t:
                            last_t = f.t
                            await ws.send(json.dumps({
                                "realtimeInput": {"mediaChunks": [{"mimeType": "image/jpeg", "data": base64.b64encode(f.jpeg(70)).decode()}]}
                            }))
                        await asyncio.sleep(1.0)

                async def recv_loop():
                    while not self._stop.is_set():
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=0.5)
                        except asyncio.TimeoutError:
                            continue
                        ev = json.loads(raw)
                        sc = ev.get("serverContent") or {}
                        if sc.get("interrupted"):
                            out.clear()
                        for part in (sc.get("modelTurn") or {}).get("parts") or []:
                            inline = part.get("inlineData")
                            if inline and "audio/pcm" in inline.get("mimeType", ""):
                                out.push(base64.b64decode(inline["data"]))
                            elif part.get("text"):
                                self.agent.emit("say", {"text": part["text"]})
                        tc = ev.get("toolCall")
                        if tc:
                            resps = []
                            for fc in tc.get("functionCalls") or []:
                                res = await asyncio.to_thread(_execute_tool, fc["name"], fc.get("args") or {}, self.agent)
                                resps.append({"id": fc.get("id", ""), "name": fc["name"], "response": res})
                            await ws.send(json.dumps({"toolResponse": {"functionResponses": resps}}))

                tasks = [asyncio.create_task(send_audio()), asyncio.create_task(send_screen()), asyncio.create_task(recv_loop())]
                try:
                    await asyncio.gather(*tasks)
                finally:
                    for t in tasks:
                        t.cancel()
        except Exception as e:  # noqa: BLE001
            if not self._stop.is_set():
                self.agent.emit("error", {"text": f"Gemini Live 断开：{e}"})
        finally:
            if mic:
                try:
                    mic.stop()
                    mic.close()
                except Exception:
                    pass
            screen.stop()
            out.stop()
            self.active = False
            self.level = 0.0
            self.agent.emit("state", {"state": "idle"})


# ============================================================================
# 3. OpenAI Realtime WebSocket 全双工（实时 24kHz 语音 + 画面 + 工具调用）
# ============================================================================

class OpenAIRealtimeSession:
    DEFAULT_MODEL = "gpt-realtime-2.1"

    def __init__(self, settings: Settings, agent: Agent):
        self.s = settings
        self.agent = agent
        self._stop = threading.Event()
        self.active = False
        self.level = 0.0

    def start(self) -> None:
        if self.active:
            return
        self._stop.clear()
        self.active = True
        threading.Thread(target=lambda: asyncio.run(self._run()), daemon=True, name="openai-realtime").start()

    def stop(self) -> None:
        self._stop.set()
        self.active = False
        self.level = 0.0

    async def _run(self) -> None:
        from urllib.parse import urlencode
        from websockets.asyncio.client import connect
        import sounddevice as sd

        key = get_key(self.s.provider) or get_key("openai")
        if not key:
            self.agent.emit("error", {"text": "OpenAI Realtime 需要 API Key（当前提供方或 OpenAI）"})
            self.active = False
            return
        model = self.s.live_model or ("qwen3.8-omni-flash-realtime" if self.s.provider == "qwen" else self.DEFAULT_MODEL)
        ws_base = ""
        is_qwen = self.s.provider == "qwen" or "qwen" in model.lower()
        if self.s.provider == "qwen":
            ws_base = "wss://dashscope.aliyuncs.com/api-ws/v1"
        else:
            base = (self.s.effective_base_url() or "https://api.openai.com/v1").rstrip("/")
            if self.s.provider not in ("openai", "custom"):
                base = "https://api.openai.com/v1"
            ws_base = base.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
        if "dashscope" in ws_base:
            is_qwen = True
        url = ws_base + "/realtime?" + urlencode({"model": model})
        out = _AudioOut(24000)
        screen = capture.ScreenStream(max_edge=896, fps=1.5)
        mic_q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=32)
        loop = asyncio.get_running_loop()
        meter = SystemAudioMeter() if self.s.block_system_audio else None
        base_thr = MIC_THRESHOLDS.get(self.s.mic_sensitivity, MIC_THRESHOLDS["near"])
        gate_hold = [0.0]

        def mic_cb(b: bytes):
            v_rms, v_ratio, _ = analyze_voice_frame(b, 24000)
            self.level = 0.6 * self.level + 0.4 * min(1.0, v_rms * 12)
            sys_peak = meter.peak() if meter is not None else 0.0
            thr = base_thr * (2.2 if (self.s.block_system_audio and sys_peak > 0.015) else 1.0)
            now = time.monotonic()
            if v_rms > thr and v_ratio >= 0.40:
                gate_hold[0] = now + 0.6
            if not out.playing:
                payload = b if now <= gate_hold[0] else (b"\x00" * len(b))
                loop.call_soon_threadsafe(lambda p=payload: mic_q.put_nowait(p) if not mic_q.full() else None)

        mic = None
        try:
            self.agent.emit("state", {"state": "thinking", "text": f"正在连接 Realtime 全双工 ({model})…"})
            ssl_ctx = ssl.create_default_context(cafile=certifi.where()) if url.startswith("wss://") else None
            async with connect(url, ssl=ssl_ctx,
                               additional_headers={"Authorization": f"Bearer {key}", "OpenAI-Beta": "realtime=v1"},
                               max_size=16 << 20) as ws:
                await ws.send(json.dumps({
                    "type": "session.update",
                    "session": {
                        "instructions": LIVE_SYSTEM,
                        "modalities": ["audio", "text"],
                        "input_audio_format": "pcm16",
                        "output_audio_format": "pcm16",
                        "turn_detection": {
                            "type": "server_vad",
                            "silence_duration_ms": 220,
                            "prefix_padding_ms": 180,
                            "create_response": True,
                        },
                        "tools": [{"type": "function", **t} for t in LIVE_TOOLS],
                    },
                }))
                out.start()
                screen.start()
                mic = open_mic_stream(self.s.mic_device, 24000, 100, mic_cb)
                self.agent.emit("state", {"state": "listening", "text": "OpenAI Realtime 已连接，直接说话"})

                turn_has_audio = [False]

                async def send_audio():
                    while not self._stop.is_set():
                        try:
                            pcm = await asyncio.wait_for(mic_q.get(), timeout=0.2)
                            await ws.send(json.dumps({"type": "input_audio_buffer.append", "audio": base64.b64encode(pcm).decode()}))
                            turn_has_audio[0] = True
                        except asyncio.TimeoutError:
                            continue

                async def send_screen():
                    last_t = 0.0
                    while not self._stop.is_set():
                        if is_qwen and (not turn_has_audio[0] or out.playing):
                            await asyncio.sleep(0.25)
                            continue
                        f = screen.latest(max_age=3.0)
                        if f is not None and f.t > last_t:
                            last_t = f.t
                            jpg = f.jpeg(60)
                            if is_qwen and len(jpg) > 180_000:
                                jpg = f.jpeg(42)
                            b64 = base64.b64encode(jpg).decode()
                            if is_qwen:
                                if not turn_has_audio[0] or out.playing:
                                    continue
                                await ws.send(json.dumps({
                                    "type": "input_image_buffer.append",
                                    "image": b64,
                                }))
                            else:
                                await ws.send(json.dumps({
                                    "type": "conversation.item.create",
                                    "item": {
                                        "type": "message", "role": "user",
                                        "content": [{"type": "input_image", "image_url": "data:image/jpeg;base64," + b64}],
                                    },
                                }))
                        await asyncio.sleep(1.0 if is_qwen else 0.75)

                async def recv_loop():
                    pending_calls: list[tuple[str, asyncio.Task]] = []
                    while not self._stop.is_set():
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=0.5)
                        except asyncio.TimeoutError:
                            continue
                        ev = json.loads(raw)
                        kind = ev.get("type", "")
                        if kind in ("response.audio.delta", "response.output_audio.delta") and ev.get("delta"):
                            out.push(base64.b64decode(ev["delta"]))
                        elif kind == "input_audio_buffer.speech_started":
                            out.clear()
                            pending_calls.clear()
                        elif kind in ("input_audio_buffer.committed", "input_audio_buffer.speech_stopped",
                                      "input_audio_buffer.cleared", "response.created"):
                            turn_has_audio[0] = False
                        elif kind == "response.function_call_arguments.done":
                            cid = ev.get("call_id") or ev.get("item_id") or ""
                            try:
                                args = json.loads(ev.get("arguments") or "{}")
                            except ValueError:
                                args = {}
                            task = asyncio.create_task(asyncio.to_thread(_execute_tool, ev.get("name", ""), args, self.agent))
                            pending_calls.append((cid, task))
                        elif kind == "response.done" and pending_calls:
                            calls = pending_calls[:]
                            pending_calls.clear()
                            for cid, task in calls:
                                try:
                                    res = await task
                                except Exception as ex:  # noqa: BLE001
                                    res = {"ok": False, "error": str(ex)}
                                await ws.send(json.dumps({
                                    "type": "conversation.item.create",
                                    "item": {"type": "function_call_output", "call_id": cid, "output": json.dumps(res, ensure_ascii=False)},
                                }))
                            await ws.send(json.dumps({"type": "response.create"}))
                        elif kind == "error":
                            err_str = str(ev.get("error") or "")
                            if any(k in err_str for k in ("Unknown function call id", "append image before append audio", "rejected function_call_output")):
                                continue
                            raise RuntimeError(err_str)

                tasks = [asyncio.create_task(send_audio()), asyncio.create_task(send_screen()), asyncio.create_task(recv_loop())]
                try:
                    await asyncio.gather(*tasks)
                finally:
                    for t in tasks:
                        t.cancel()
        except Exception as e:  # noqa: BLE001
            if not self._stop.is_set():
                self.agent.emit("error", {"text": f"OpenAI Realtime 断开：{e}"})
        finally:
            if mic:
                try:
                    mic.stop()
                    mic.close()
                except Exception:
                    pass
            screen.stop()
            out.stop()
            self.active = False
            self.level = 0.0
            self.agent.emit("state", {"state": "idle"})


def make_live(settings: Settings, agent: Agent, on_transcript: Callable[[str], None], speaker: Speaker | None = None):
    if settings.live_backend == "gemini-live":
        return GeminiLiveSession(settings, agent)
    if settings.live_backend == "openai-realtime":
        return OpenAIRealtimeSession(settings, agent)
    return VADLiveSession(settings, agent, on_transcript, speaker=speaker)
