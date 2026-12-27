"""实时声学回声消除（AEC）：Windows WASAPI 扬声器环回参考信号 + 频域自适应滤波（FDAF/NLMS）。

原理：
1. 通过 pyaudiowpatch 以 WASAPI Loopback 捕获电脑扬声器正在播放的精确数字音频 x[n]；
2. 实时估计扬声器到麦克风的房间声学传递函数 H(f)（带在线指数滑动更新），
   从麦克风信号 D(f) 中减去估计的扬声器回声 H(f)·X(f)，并做残余回声谱减；
3. 当扬声器静音时零失真直通麦克风；即使电脑在放视频/音乐，你依然可以清晰说话操控电脑。
"""
from __future__ import annotations

import threading
import time
from collections import deque

import numpy as np


class LoopbackCapture:
    """捕获 Windows 默认扬声器正在播放的真实音频，实时重采样到 16kHz 单声道 float32。"""

    def __init__(self, target_rate: int = 16000):
        self.target_rate = target_rate
        self._buf: deque[np.ndarray] = deque(maxlen=12)  # 保留约 600ms 历史参考
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._pa = None
        self._stream = None
        self.active = False
        self.peak = 0.0

    def start(self) -> bool:
        if self.active:
            return True
        try:
            import pyaudiowpatch as pyaudio
            self._pa = pyaudio.PyAudio()
            wasapi = self._pa.get_host_api_info_by_type(pyaudio.paWASAPI)
            default_out = self._pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
            loopback = None
            if default_out.get("isLoopbackDevice"):
                loopback = default_out
            else:
                for lb in self._pa.get_loopback_device_info_generator():
                    if default_out["name"] in lb["name"]:
                        loopback = lb
                        break
            if loopback is None:
                self.stop()
                return False
            src_rate = int(loopback["defaultSampleRate"])
            ch = max(1, int(loopback["maxInputChannels"]))
            frames_per_buf = max(256, int(src_rate * 0.05))  # 50ms 块

            def cb(in_data, frame_count, time_info, status):
                a = np.frombuffer(in_data, dtype=np.float32)
                if ch > 1:
                    a = a.reshape(-1, ch).mean(axis=1)
                if src_rate != self.target_rate and a.size >= 2:
                    n_out = max(1, int(round(a.size * self.target_rate / src_rate)))
                    x_old = np.linspace(0.0, 1.0, a.size, endpoint=False)
                    x_new = np.linspace(0.0, 1.0, n_out, endpoint=False)
                    a = np.interp(x_new, x_old, a).astype(np.float32)
                self.peak = float(np.max(np.abs(a))) if a.size else 0.0
                with self._lock:
                    self._buf.append(a)
                return (None, pyaudio.paContinue)

            self._stream = self._pa.open(
                format=pyaudio.paFloat32,
                channels=ch,
                rate=src_rate,
                frames_per_buffer=frames_per_buf,
                input=True,
                input_device_index=loopback["index"],
                stream_callback=cb,
            )
            self._stream.start_stream()
            self.active = True
            return True
        except Exception:
            self.stop()
            return False

    def latest(self, n_samples: int) -> np.ndarray:
        """取最近 n_samples 个扬声器参考样本（无声音时返回全 0）。"""
        with self._lock:
            if not self._buf:
                return np.zeros(n_samples, dtype=np.float32)
            cat = np.concatenate(list(self._buf))
        if cat.size >= n_samples:
            return cat[-n_samples:]
        out = np.zeros(n_samples, dtype=np.float32)
        out[-cat.size:] = cat
        return out

    def stop(self) -> None:
        self.active = False
        self._stop.set()
        if self._stream is not None:
            try:
                self._stream.stop_stream()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        if self._pa is not None:
            try:
                self._pa.terminate()
            except Exception:
                pass
            self._pa = None


class AdaptiveAEC:
    """频域自适应回声消除器（FDAF / NLMS + 残余回声谱减）。
    每帧 50ms（800 samples@16kHz），耗时 <0.5ms，纯 numpy 实现。"""

    def __init__(self, rate: int = 16000, use_loopback: bool = True):
        self.rate = rate
        self._loopback = LoopbackCapture(rate) if use_loopback else None
        self._H: np.ndarray | None = None  # 房间声学传递函数估计
        self._px: np.ndarray | None = None
        self._mu = 0.25  # NLMS 步长

    def start(self) -> bool:
        return self._loopback.start() if self._loopback else False

    def stop(self) -> None:
        if self._loopback:
            self._loopback.stop()

    @property
    def ref_peak(self) -> float:
        return self._loopback.peak if (self._loopback and self._loopback.active) else 0.0

    def process_frame(self, mic_pcm: bytes, ref: np.ndarray | None = None) -> bytes:
        """输入一帧麦克风 PCM16，结合扬声器参考帧输出回声消除后的纯净 PCM16。"""
        mic = np.frombuffer(mic_pcm, dtype=np.int16).astype(np.float32) / 32768.0
        n = mic.size
        if n < 64:
            return mic_pcm
        if ref is None:
            if not self._loopback or not self._loopback.active:
                return mic_pcm
            ref = self._loopback.latest(n)
        if ref.size != n:
            r2 = np.zeros(n, dtype=np.float32)
            k = min(n, ref.size)
            r2[-k:] = ref[-k:]
            ref = r2
        # 扬声器几乎静音时直接无损直通，不损伤人声
        ref_rms = float(np.sqrt(np.mean(ref * ref)))
        if ref_rms < 0.003:
            return mic_pcm

        # 频域自适应回声抵消
        win = np.hanning(n).astype(np.float32)
        D = np.fft.rfft(mic * win)
        X = np.fft.rfft(ref * win)
        if self._H is None or self._H.size != D.size:
            self._H = np.zeros_like(D)
            self._px = np.full(D.size, 1e-4, dtype=np.float32)

        # 估计回声频谱并相减
        Y_hat = self._H * X
        E = D - Y_hat

        # 双讲检测（Double-Talk Detection）：仅当人声未明显盖过回声时更新滤波器，防止人声把 H(f) 带偏
        mic_rms = float(np.sqrt(np.mean(mic * mic)))
        err_rms = float(np.sqrt(np.mean(np.abs(E) ** 2)) / max(1.0, n))
        if mic_rms < ref_rms * 2.5 or err_rms < mic_rms * 0.8:
            power_x = (np.abs(X) ** 2).astype(np.float32)
            self._px = 0.7 * self._px + 0.3 * power_x
            step = self._mu / (self._px + 1e-3)
            self._H = self._H + step * E * np.conj(X)
            # 限制传递函数增益上限，保证数值稳定
            mag_h = np.abs(self._H)
            self._H = np.where(mag_h > 4.0, self._H * (4.0 / np.maximum(mag_h, 1e-6)), self._H)

        # 温和残余回声抑制（谱减，保留近场人声穿透能力）
        mag_e = np.abs(E)
        mag_y = np.abs(Y_hat)
        post_gain = np.maximum(0.15, (mag_e - 0.55 * mag_y) / (mag_e + 1e-6))
        clean = np.fft.irfft(E * post_gain, n=n)
        # 补偿汉宁窗边缘轻微衰减
        out = np.clip(clean / np.maximum(win, 0.35), -1.0, 1.0)
        return (out * 32767.0).astype(np.int16).tobytes()
