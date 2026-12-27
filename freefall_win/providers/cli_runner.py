"""本机已登录 CLI 订阅会话通道（Codex CLI / Claude Code / Gemini CLI / OpenCode）。

免填 API Key，直接复用用户本机已登录的 CLI 工具（如 `codex`、`claude`、`gemini`、`opencode`），
通过无窗口子进程 + stdin/图片附件驱动 Freefall 规划执行。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Iterator

from freefall_win.core.config import Settings, data_dir
from freefall_win.providers.llm import Msg, Provider, ProviderError


_CLI_BIN = {
    "cli-codex": "codex",
    "cli-claude": "claude",
    "cli-gemini": "gemini",
    "cli-opencode": "opencode",
}


def find_cli_executable(cmd_name: str) -> list[str] | None:
    """查找本机 CLI 可执行路径，兼容 Windows npm 的 .cmd / .ps1。"""
    # 优先找 .exe 或 .cmd，避免直接调 .ps1 时弹窗
    for ext in ("", ".exe", ".cmd", ".bat", ".ps1"):
        hit = shutil.which(cmd_name + ext if ext and not cmd_name.endswith(ext) else cmd_name)
        if hit:
            low = hit.lower()
            if low.endswith(".ps1"):
                return ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", hit]
            return [hit]
    return None


def detect_cli_tools() -> dict[str, bool]:
    """检测本机已安装的 CLI 订阅工具。"""
    return {fmt: (find_cli_executable(bin_name) is not None) for fmt, bin_name in _CLI_BIN.items()}


def _build_prompt_text(system: str, messages: list[Msg], image_paths: list[Path]) -> str:
    parts: list[str] = []
    if system.strip():
        parts.append(f"[SYSTEM INSTRUCTIONS]\n{system.strip()}")
    if len(messages) > 1:
        hist = []
        for m in messages[:-1][-6:]:
            role = "Assistant" if m.role == "assistant" else "User"
            hist.append(f"{role}: {m.text.strip()[:1200]}")
        parts.append("[RECENT HISTORY]\n" + "\n".join(hist))
    last = messages[-1] if messages else Msg("user", "")
    img_note = ""
    if image_paths:
        paths_txt = "\n".join(f"- Screenshot file: {p}" for p in image_paths)
        img_note = f"[ATTACHED SCREENSHOTS]\n{paths_txt}\n\n"
    parts.append(f"[CURRENT OBSERVATION & TASK]\n{img_note}{last.text.strip()}")
    parts.append("Reply with Freefall command lines ONLY (no markdown fences, no prose).")
    return "\n\n".join(parts)


class CLIProvider(Provider):
    """通过本机已登录的 CLI 工具（Codex / Claude / Gemini / OpenCode）流式推理。"""

    def __init__(self, settings: Settings):
        super().__init__(settings)
        self.fmt = settings.effective_format()
        self.bin_name = _CLI_BIN.get(self.fmt, "codex")
        self.name = f"{settings.provider}:{self.model or self.bin_name}"

    def warmup(self) -> None:
        return None

    def _prepare_images(self, messages: list[Msg]) -> list[Path]:
        if not messages or not messages[-1].images:
            return []
        tmp_dir = data_dir() / "cli_tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        out: list[Path] = []
        ts = int(time.time() * 1000)
        for idx, raw in enumerate(messages[-1].images):
            p = tmp_dir / f"screen_{ts}_{threading.get_ident()}_{idx}.jpg"
            p.write_bytes(raw)
            out.append(p)
        return out

    def _build_command(self, exe: list[str], prompt_text: str, image_paths: list[Path]) -> tuple[list[str], str | None]:
        model = (self.model or "").strip()
        if model in ("default", "auto", ""):
            model = ""

        if self.fmt == "cli-codex":
            cmd = [*exe, "exec", "--skip-git-repo-check", "--ephemeral", "-s", "read-only"]
            if model:
                cmd += ["-m", model]
            for img in image_paths:
                cmd += ["-i", str(img)]
            cmd.append("-")  # 从 stdin 读取 prompt
            return cmd, prompt_text

        if self.fmt == "cli-claude":
            cmd = [*exe, "-p", "--output-format", "stream-json", "--verbose"]
            if model:
                cmd += ["--model", model]
            return cmd, prompt_text

        if self.fmt == "cli-gemini":
            cmd = [*exe]
            if model:
                cmd += ["-m", model]
            cmd += ["-p", prompt_text]
            return cmd, None

        if self.fmt == "cli-opencode":
            cmd = [*exe, "run"]
            if model:
                cmd += ["-m", model]
            for img in image_paths:
                cmd += ["-f", str(img)]
            cmd.append(prompt_text)
            return cmd, None

        raise ProviderError(f"不支持的 CLI 通道协议：{self.fmt}")

    def _parse_stream_line(self, line: str) -> str:
        """兼容 stream-json（Claude）与纯文本行输出（Codex / Gemini / OpenCode）。"""
        s = line.strip()
        if not s:
            return ""
        if self.fmt == "cli-claude" and s.startswith("{"):
            try:
                obj = json.loads(s)
            except Exception:
                return ""
            typ = obj.get("type", "")
            if typ == "stream_event":
                delta = ((obj.get("event") or {}).get("delta") or {})
                if delta.get("type") == "text_delta":
                    return delta.get("text") or ""
            elif typ == "assistant":
                blocks = ((obj.get("message") or {}).get("content") or [])
                texts = [b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"]
                return "".join(texts)
            elif typ == "result" and obj.get("is_error"):
                raise ProviderError(f"Claude CLI 错误：{obj.get('result') or '未知错误'}")
            return ""
        # 过滤常见 markdown 代码围栏
        if s.startswith("```"):
            return ""
        return line

    def stream(self, system: str, messages: list[Msg], stop: threading.Event) -> Iterator[str]:
        exe = find_cli_executable(self.bin_name)
        if not exe:
            raise ProviderError(
                f"未检测到本机 CLI「{self.bin_name}」：请先安装并完成登录（如 `npm i -g` 后运行 `{self.bin_name}` 登录）"
            )
        img_paths = self._prepare_images(messages)
        proc: subprocess.Popen | None = None
        try:
            prompt_text = _build_prompt_text(system, messages, img_paths)
            cmd, stdin_text = self._build_command(exe, prompt_text, img_paths)
            env = os.environ.copy()
            env.setdefault("NO_COLOR", "1")
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                creationflags=0x08000000 if os.name == "nt" else 0,
            )
            if stdin_text is not None and proc.stdin is not None:
                try:
                    proc.stdin.write(stdin_text)
                    proc.stdin.close()
                except Exception:
                    pass

            emitted = False
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                if stop.is_set():
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                    return
                chunk = self._parse_stream_line(raw_line)
                if chunk:
                    emitted = True
                    yield chunk if chunk.endswith("\n") else (chunk + "\n")

            rc = proc.wait(timeout=15)
            if rc != 0 and not emitted and not stop.is_set():
                err = ""
                try:
                    err = (proc.stderr.read() if proc.stderr else "").strip()
                except Exception:
                    pass
                raise ProviderError(
                    f"{self.bin_name} CLI 调用失败 (code={rc})：{err[:280] or '请确认已在本机完成该 CLI 登录'}"
                )
        finally:
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                except Exception:
                    pass
            for p in img_paths:
                try:
                    p.unlink(missing_ok=True)
                except Exception:
                    pass
