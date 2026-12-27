"""端侧极速离线 ASR（Sherpa-ONNX + SenseVoice-small INT8）：
- 纯本地 CPU 运行，延迟 <150ms，支持中/英/日/韩/粤语自动识别与标点，完全免费离线；
- 模型存放在 %APPDATA%/FreefallWin/models/sensevoice，支持一键下载或指定本地路径。
"""
from __future__ import annotations

import tarfile
import threading
from pathlib import Path
from typing import Callable

import httpx
import numpy as np

from freefall_win.core.config import data_dir

MODEL_DIR_NAME = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
MODEL_URLS = [
    f"https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/{MODEL_DIR_NAME}.tar.bz2",
    f"https://hf-mirror.com/csukuangfj/{MODEL_DIR_NAME}/resolve/main/{MODEL_DIR_NAME}.tar.bz2",
]

_recognizer = None
_lock = threading.Lock()


def model_root() -> Path:
    return data_dir() / "models" / "sensevoice"


def find_model_files() -> tuple[Path, Path] | None:
    root = model_root()
    for base in (root, root / MODEL_DIR_NAME):
        onnx = base / "model.int8.onnx"
        if not onnx.exists():
            onnx = base / "model.onnx"
        tok = base / "tokens.txt"
        if onnx.exists() and tok.exists():
            return onnx, tok
    return None


def is_ready() -> bool:
    return find_model_files() is not None


def download_model(on_progress: Callable[[str], None] | None = None) -> tuple[Path, Path]:
    """一键下载 SenseVoice INT8 模型（约 155MB）并解压到本机模型目录。"""
    found = find_model_files()
    if found:
        return found
    root = model_root()
    root.mkdir(parents=True, exist_ok=True)
    archive = root / f"{MODEL_DIR_NAME}.tar.bz2"
    last_err = None
    for url in MODEL_URLS:
        try:
            if on_progress:
                on_progress("正在下载 SenseVoice 端侧语音模型 (~155MB)…")
            with httpx.stream("GET", url, follow_redirects=True, timeout=httpx.Timeout(120.0, connect=15.0)) as r:
                if r.status_code >= 400:
                    raise RuntimeError(f"HTTP {r.status_code}")
                total = int(r.headers.get("content-length") or 0)
                done = 0
                with open(archive, "wb") as fh:
                    for chunk in r.iter_bytes(262144):
                        fh.write(chunk)
                        done += len(chunk)
                        if on_progress and total:
                            on_progress(f"下载 SenseVoice 模型：{done * 100 // total}% ({done // (1024 * 1024)}/{total // (1024 * 1024)}MB)")
            if on_progress:
                on_progress("正在解压模型…")
            with tarfile.open(archive, "r:bz2") as tf:
                tf.extractall(root)
            try:
                archive.unlink()
            except OSError:
                pass
            found = find_model_files()
            if found:
                return found
        except Exception as e:  # noqa: BLE001
            last_err = e
            continue
    raise RuntimeError(f"下载 SenseVoice 模型失败：{last_err}")


def transcribe_pcm(pcm: bytes, rate: int = 16000, language: str = "auto") -> str:
    global _recognizer
    try:
        import sherpa_onnx
    except ImportError as e:
        raise RuntimeError("未安装 sherpa-onnx，请运行 pip install sherpa-onnx") from e
    found = find_model_files()
    if not found:
        raise RuntimeError("尚未下载端侧 SenseVoice 模型：请在「设置 > 语音」点击「下载离线模型」")
    onnx, tokens = found
    with _lock:
        if _recognizer is None:
            _recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(onnx),
                tokens=str(tokens),
                language=language or "auto",
                use_itn=True,
                num_threads=4,
            )
    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    stream = _recognizer.create_stream()
    stream.accept_waveform(rate, samples)
    _recognizer.decode_stream(stream)
    return (stream.result.text or "").strip()
