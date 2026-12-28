"""大脑：看屏幕 -> 规划模型流式写命令 -> 每写完一行就过安全门并执行 -> 等画面稳定 -> 再看。

速度来自：
- 命令逐行执行：模型还在写第二行，第一行已经点下去了
- 截屏与 UIA 元素表并行采集；按住说话期间就预先采集（预取），松手即用
- 画面稳定门：动作后不是死等，而是屏幕一停就继续
- 即时命令：常见操作不走模型
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import queue
import threading
import time
import traceback
from dataclasses import dataclass, field
from typing import Callable

from freefall_win.core import app_notes
from freefall_win.desktop import capture
from freefall_win.agent import instant
from freefall_win.agent import intent_fast
from freefall_win.core import memory
from freefall_win.desktop import uia
from freefall_win.desktop import win32
from freefall_win.agent.commands import ACTING, INK, Command, ParseError, describe, parse
from freefall_win.core.config import Settings, data_dir, redact_secrets
from freefall_win.desktop.executor import Executor, installed_apps
from freefall_win.core.ledger import TaskLedger, is_long_task, latest_resumable, run_deterministic_checks
from freefall_win.agent.prompt import INTENT_PROMPT, VERIFY_GATE_PROMPT, build_context, build_intent_context, system_prompt
from freefall_win.providers.llm import Demo, Msg, Provider, ProviderError, lines_from, make_provider
from freefall_win.core.safety import SafetyGate

EventFn = Callable[[str, dict], None]
ConfirmFn = Callable[[str, str], bool]


@dataclass
class Observation:
    frame: capture.Frame
    elements: list[uia.Element]
    hwnd: int
    app: str
    title: str
    windows: list[str] = field(default_factory=list)
    uia_ms: float = 0.0
    monitors_info: str = ""
    t: float = field(default_factory=time.monotonic)


AskFn = Callable[[str, list[str]], str | None]


class Agent:
    def __init__(self, settings: Settings, on_event: EventFn, confirm: ConfirmFn | None = None,
                 ask_fn: AskFn | None = None):
        self.s = settings
        self.emit = on_event
        self.confirm = confirm or (lambda desc, reason: False)
        self.ask_fn = ask_fn
        self.stop = threading.Event()
        self.executor = Executor(settings.mode, self.stop)
        self.busy = False
        self.started_at = 0.0
        self.history: list[str] = []
        self.history_t = 0.0
        self.last_scroll: tuple[float, int, int] | None = None
        self._prefetch: cf.Future | None = None
        self._pool = cf.ThreadPoolExecutor(4, thread_name_prefix="ff")
        self._thread: threading.Thread | None = None
        self.provider = None
        self._web_state = ""
        self._web_dirty = False
        self._forced_monitor: win32.Monitor | None = None
        self._locked_target: tuple[int, str, str] | None = None  # (hwnd, proc, title)
        self._ledger: TaskLedger | None = None
        # 未完成指令与排队执行队列：前一条执行中收到新指令 -> 排队快速顺序执行；明确纠偏才打断
        self._queue: list[tuple[str, tuple[int, int] | None]] = []
        self._queue_lock = threading.Lock()
        self._pending_utterances: list[str] = []
        self._recent_steps: list[str] = []
        self._last_done_t: float = 0.0
        self._gen: int = 0  # 任务代数，用于打断重规划时避免旧线程清理影响新任务

    # ------------------------------------------------------------ 外部接口
    def reload(self, settings: Settings) -> None:
        self.s = settings
        self.provider = None

    def _provider(self):
        if self.provider is None:
            self.provider = make_provider(self.s)
        return self.provider

    def prefetch(self) -> None:
        """按住说话时调用：提前截屏 + 读元素 + 预热模型连接。"""
        if self.busy:
            return
        self._prefetch = self._pool.submit(self.observe)
        self._pool.submit(lambda: self._provider().warmup())

    @staticmethod
    def _is_override(text: str) -> bool:
        """只有用户明确要求“打断/重来/改成/换成”时才强行中断当前任务，否则排队顺序执行。"""
        import re
        return bool(re.match(r"^(?:先停|停一下|别做|不要做|不对|错了|重来|重新|改成|换成|改为|instead|cancel that|scratch that)", text.strip(), re.I))

    def submit(self, text: str, pointer: tuple[int, int] | None = None, *, interrupt: bool = False, force_interrupt: bool = False) -> bool:
        text = (text or "").strip()
        if not text:
            return False
        if self.busy:
            if not interrupt:
                return False
            if force_interrupt or self._is_override(text):
                # 明确纠偏/重来：打断当前任务并清空队列，立刻执行新意图
                self.cancel("收到纠偏指令，切换执行", clear_pending=True)
                if self._thread and self._thread.is_alive():
                    self._thread.join(timeout=0.6)
            else:
                # 新的有意义可执行指令：放入 FIFO 队列，当前任务一完成立刻 0 延迟接续执行
                with self._queue_lock:
                    self._queue.append((text, pointer))
                    pos = len(self._queue)
                self.emit("queued", {"text": text, "pos": pos})
                return True
        return self._start_now(text, pointer)

    def _start_now(self, text: str, pointer: tuple[int, int] | None) -> bool:
        if self._pending_utterances:
            self._pending_utterances = (self._pending_utterances + [text])[-6:]
            continued = True
        else:
            self._pending_utterances = [text]
            self._recent_steps = []
            continued = False
        self._gen += 1
        gen = self._gen
        utterances = list(self._pending_utterances)
        prior_steps = list(self._recent_steps)
        self.stop = threading.Event()
        self.executor.stop = self.stop
        self.busy = True
        self.executor.mode = self.s.mode
        self._thread = threading.Thread(
            target=self._run, args=(text, pointer, gen, utterances, prior_steps, self.stop, continued), daemon=True, name="agent"
        )
        self._thread.start()
        return True

    def cancel(self, reason: str = "已停止", *, clear_pending: bool = True) -> None:
        if clear_pending:
            with self._queue_lock:
                self._queue.clear()
            self._pending_utterances.clear()
            self._recent_steps.clear()
        if not self.busy:
            return
        self.stop.set()
        self.executor.release_everything()
        self.emit("stopped", {"reason": reason})

    def user_input(self) -> None:
        """钩子发现用户真实操作（非我们注入的）时调用：驾驶/演练模式下用户接管。"""
        if (self.busy and self.s.user_takeover and self.s.mode in ("drive", "dry-run")
                and time.monotonic() - self.started_at > 0.6
                and time.monotonic() - self.executor.last_injected > 0.25):
            self.cancel("你连续点击了鼠标左键或按了键盘，已交还控制")

    # ------------------------------------------------------------ 观察
    def set_locked_app(self, hwnd: int, proc: str = "", title: str = "") -> None:
        if hwnd > 0:
            self._locked_target = (int(hwnd), proc.strip(), title.strip())
        else:
            self._locked_target = None

    def observe(self) -> Observation:
        mon = self._forced_monitor or win32.working_monitor()
        hwnd = win32.foreground_window()
        if self._locked_target:
            lh, lproc, _ltitle = self._locked_target
            if lh and win32.user32.IsWindow(lh):
                if hwnd != lh:
                    win32.bring_to_front(lh)
                    hwnd = lh
            elif lproc:
                found_title = win32.focus_window_by_name(lproc)
                if found_title:
                    hwnd = win32.foreground_window()
                    self._locked_target = (hwnd, lproc, found_title)
            if hwnd:
                r = win32.window_rect(hwnd)
                if r:
                    mon = win32.monitor_for_point(r[0] + r[2] // 2, r[1] + r[3] // 2)
        ours = hwnd and win32.window_pid(hwnd) == __import__("os").getpid()
        if not self._forced_monitor and hwnd and not ours:
            r = win32.window_rect(hwnd)
            if r and r[2] > 80 and r[3] > 80:
                mon = win32.monitor_for_point(r[0] + r[2] // 2, r[1] + r[3] // 2)
        clip = (mon.left, mon.top, mon.width, mon.height)
        priv_pats = [x.strip() for x in (self.s.privacy_apps or "").split(",") if x.strip()]
        priv_only = (self.s.private_app or "").strip()
        is_priv = bool(hwnd and not ours and ((priv_pats and win32.is_privacy_window(hwnd, priv_pats)) or (priv_only and not win32.is_private_allowed(hwnd, priv_only))))
        # 全并行：UIA 元素、窗口列表、截屏同步开工，节省 20~50ms 串行开销
        fut_el = self._pool.submit(uia.elements, hwnd, clip) if (self.s.use_elements and hwnd and not ours and not is_priv) else None
        fut_wins = self._pool.submit(win32.list_windows_with_rects, 10)
        t0 = time.perf_counter()
        frame = capture.capture(mon, self.s.image_max)
        mask_rects = []
        if priv_pats:
            mask_rects.extend(win32.privacy_rects(priv_pats))
        if priv_only:
            mask_rects.extend(win32.non_private_rects(priv_only))
        if mask_rects:
            frame = capture.mask_privacy(frame, mask_rects)
        els = fut_el.result() if fut_el else []
        uia_ms = (time.perf_counter() - t0) * 1000
        app, title = win32.active_app()
        if priv_only and hwnd and not ours and not win32.is_private_allowed(hwnd, priv_only):
            app, title = "(已隐藏非白名单应用)", ""
        if hwnd and not ours and app and app != "Freefall" and title:
            self.emit("window", {"hwnd": hwnd, "title": title})
        mons = win32.monitors()
        wins = []
        for _h, p, t, r in fut_wins.result():
            if priv_only and priv_only.lower() not in f"{p} {t}".lower():
                continue
            m_tag = win32.monitor_label(win32.monitor_for_point(r[0] + r[2] // 2, r[1] + r[3] // 2), mons) if len(mons) > 1 else ""
            base = f"{p}: {t}" if p else t
            wins.append(f"{base} [{m_tag}]" if m_tag else base)
        return Observation(frame, els, hwnd, app, title, wins, uia_ms, win32.monitor_summary(mon))

    def _fresh_observation(self) -> Observation:
        f = self._prefetch
        self._prefetch = None
        if f is not None:
            try:
                ob = f.result(timeout=3)
                if time.monotonic() - ob.t < 20 and ob.hwnd == win32.foreground_window():
                    return ob
            except Exception:
                pass
        return self.observe()

    # ------------------------------------------------------------ 主循环
    def _run(self, text: str, pointer: tuple[int, int] | None, gen: int = 0,
             utterances: list[str] | None = None, prior_steps: list[str] | None = None,
             stop: threading.Event | None = None, continued: bool = False) -> None:
        stop = stop or self.stop
        self.started_at = time.monotonic()
        mode = self.s.mode
        # 把所有未处理的指令合成为完整主任务，避免模型遗忘前面说的内容
        full_task = " ； ".join(utterances) if (utterances and len(utterances) > 1) else text
        record = {"t": time.time(), "task": full_task, "mode": mode, "provider": f"{self.s.provider}:{self.s.effective_model()}",
                  "steps": [], "summary": "", "ok": False}
        self.emit("task", {"text": full_task, "added": text, "continued": continued, "mode": mode})
        try:
            if time.monotonic() - self.history_t > 900:
                self.history.clear()
            if (not utterances or len(utterances) <= 1) and self._try_instant(text, pointer, record):
                record["ok"] = True
                if gen == self._gen:
                    self._pending_utterances.clear()
                    self._recent_steps.clear()
                return
            if self.s.workflow_memory and mode not in ("dry-run", "guide") and self._try_memory_fast(full_task, record):
                record["ok"] = True
                if gen == self._gen:
                    self._pending_utterances.clear()
                    self._recent_steps.clear()
                return
            summary = self._plan_loop(full_task, mode, record, utterances=utterances, prior_steps=prior_steps, stop=stop)
            record["summary"] = summary or ""
            record["ok"] = summary is not None
            if summary is not None:
                self.history.append(f"user: {full_task} -> you: {summary}")
                self.history_t = time.monotonic()
                if gen == self._gen:
                    # 只有真正完成任务后，才清空未处理队列
                    self._pending_utterances.clear()
                    self._recent_steps.clear()
                    self._last_done_t = time.monotonic()
        except ProviderError as e:
            record["summary"] = str(e)
            self.emit("error", {"text": str(e)})
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            record["summary"] = f"{type(e).__name__}: {e}"
            self.emit("error", {"text": f"出错了：{e}"})
        finally:
            self.executor.release_everything()
            if gen == self._gen:
                self._log("history.jsonl", record)
                next_job = None
                if not stop.is_set():
                    with self._queue_lock:
                        if self._queue:
                            next_job = self._queue.pop(0)
                if next_job is not None:
                    # 上一条完成，立刻无缝执行队列中的下一条指令（0 延迟快速接续）
                    self._pending_utterances.clear()
                    self._recent_steps.clear()
                    self._start_now(next_job[0], next_job[1])
                else:
                    self._forced_monitor = None
                    self.busy = False
                    self.emit("idle", {"ok": record["ok"], "summary": record["summary"]})
                    self._emit_next_suggestions(text, record.get("summary", ""),
                                                [s.get("raw", "") for s in record.get("steps") or [] if s.get("status") == "ok"],
                                                record.get("next_items") or [])

    def _try_instant(self, text: str, pointer, record) -> bool:
        intent = instant.match(text, last_scroll=self.last_scroll, now=time.monotonic())
        if intent is None:
            return False
        if intent.kind == "open":
            from freefall_win.desktop.executor import resolve_open
            if resolve_open(intent.text)[0] in ("search", "none"):
                return False  # 不认识的名字（可能是一句完整任务），交给模型
        ob = self._fresh_observation()
        f = ob.frame
        px = f.from_screen(*pointer) if pointer else f.from_screen(*win32.cursor_pos())
        try:
            lines = instant.plan(intent, f.width, f.height, px)
        except instant.InstantError as e:
            self.emit("error", {"text": str(e)})
            return True
        self.emit("state", {"state": "working", "text": "即时命令"})
        t0 = time.perf_counter()
        for line in lines:
            cmd = parse(line)
            res = self._execute(cmd, ob, "pixels", SafetyGate(self.s.mode, self.s.confirmations, text), [], [], record)
            if cmd.verb == "scroll" and res == "ok":
                self.last_scroll = (time.monotonic(), int(cmd.args["dx"]), int(cmd.args["dy"]))
        ms = (time.perf_counter() - t0) * 1000
        record["summary"] = "即时命令：" + "; ".join(lines)
        self.emit("done", {"text": f"{describe(parse(lines[0]))}（即时，{ms:.0f}ms）"})
        return True

    def _try_memory_fast(self, task: str, record: dict) -> bool:
        """命中确定性技能记忆时秒级直通，跳过大模型调用。"""
        app_now, _ = win32.active_app()
        lines = memory.fast_replay(task, app_now)
        if not lines:
            return False
        ob = self._fresh_observation()
        gate = SafetyGate(self.s.mode, self.s.confirmations, task, full_access=self.s.full_access)
        self.emit("state", {"state": "working", "text": "技能记忆极速执行"})
        t0 = time.perf_counter()
        confirmed: list[str] = []
        feedback: list[str] = []
        for raw in lines:
            if self.stop.is_set():
                return False
            cmd = parse(raw)
            if cmd is None:
                continue
            res = self._execute(cmd, ob, "pixels", gate, confirmed, feedback, record)
            if res in ("denied", "stale", "error", "stopped"):
                return False
        ms = (time.perf_counter() - t0) * 1000
        record["summary"] = f"极速复用记忆（{ms:.0f}ms）"
        self.emit("done", {"text": f"已完成（技能极速复用，{ms:.0f}ms）"})
        return True

    def _plan_loop(self, task: str, mode: str, record: dict, *,
                   utterances: list[str] | None = None, prior_steps: list[str] | None = None,
                   stop: threading.Event | None = None) -> str | None:
        stop = stop or self.stop
        provider = self._provider()
        space = self.s.effective_space()
        resumed = None
        if any(k in task for k in ("继续上次", "恢复上次", "继续未完成")):
            resumed = latest_resumable()
            if resumed:
                task = resumed.task or resumed.goal
        long_mode = bool(resumed) or is_long_task(task, self.s.long_task_mode)
        self._ledger = resumed if resumed else (TaskLedger(goal=task, max_turns=self.s.max_turns_long) if (long_mode and mode not in ("dry-run", "guide")) else None)
        gate = SafetyGate(mode, self.s.confirmations, task, full_access=self.s.full_access)
        max_turns = (self.s.max_turns_long if long_mode else self.s.max_turns)
        if mode == "dry-run":
            max_turns = min(self.s.max_turns, 10)
        confirmed: list[str] = []
        feedback: list[str] = []
        notes: list[str] = []
        messages: list[Msg] = []
        zoom = None
        empty_turns = 0
        last_turn_raw = ""
        repeat_turns = 0
        recent_turn_cmds: list[str] = []
        ask_count = len(self._ledger.questions) if self._ledger else 0
        task_t0 = time.monotonic()
        last_fp = self._ledger.state_fingerprint() if self._ledger else ""
        stale_ledger_turns = 0
        plan_text = ""
        memories = memory.recall(task) if (self.s.workflow_memory and mode != "guide") else []
        last_app = ""

        turn = (self._ledger.turn if resumed else 0)
        while turn < max_turns:
            turn += 1
            if stop.is_set():
                return None
            # 墙钟预算检查（长任务）
            if self._ledger and mode not in ("dry-run", "guide"):
                if (time.monotonic() - task_t0) > max(1, self.s.task_budget_minutes) * 60:
                    self._ledger.save()
                    sc = self._ledger.checkpoint_score()
                    self.emit("error", {"text": f"长任务达到时间预算（{self.s.task_budget_minutes}分钟），已保存进度 {sc['passed']}/{sc['total']} 项"})
                    return None
                self._ledger.turn = turn
                self._ledger.max_turns = max_turns
                sc = self._ledger.checkpoint_score()
                gate.ledger_summary = f"{sc['passed']}/{sc['total']}项"
            # 短任务跑到第 12 轮仍未结束 -> 自动升级为长任务模式
            if turn == 12 and self._ledger is None and self.s.long_task_mode != "never" and mode not in ("dry-run", "guide"):
                self._ledger = TaskLedger(goal=task, max_turns=self.s.max_turns_long)
                for idx, st in enumerate(confirmed[-10:], 1):
                    self._ledger.add_item(f"已执行步骤{idx}: {st[:45]}")
                    self._ledger.set_item_status(str(idx), "done", "早期轮次已执行")
                max_turns = self.s.max_turns_long
                long_mode = True
                feedback.append("Auto-upgraded to Long-task mode: maintain Task Ledger with item add/done/fact before proceeding.")
            # 第 3 轮仍无 item 的兜底提醒
            if self._ledger is not None and turn == 3 and not self._ledger.items:
                feedback.append("Reminder: emit `goal` and `item add` lines to track sub-tasks in Task Ledger.")

            self.emit("state", {"state": "thinking", "text": f"第 {turn} 步"})
            t_turn = time.perf_counter()
            ob = self._fresh_observation() if turn == 1 else self.observe()
            if ob.app and ob.app != "Freefall":
                last_app = ob.app
            f = ob.frame
            cur = f.from_screen(*win32.cursor_pos())
            el_lines = [self._fmt_el(e, f, space) for e in ob.elements]
            el_lines = [x for x in el_lines if x]
            use_som = self.s.som_overlay and self.s.effective_format() not in ("gemini-cu", "openai-cu", "anthropic-cu")
            apps_hint = ""
            if turn == 1 or any("open" in fb.lower() or "找不到" in fb for fb in feedback):
                apps_hint = ", ".join(name for name, _aid in installed_apps()[:45])
            ctx = build_context(task=task, width=f.width, height=f.height, turn=turn, max_turns=max_turns,
                                app=ob.app, title=ob.title, cursor=self._to_space(cur, f, space) if cur else None,
                                elements=el_lines, held=self.executor.held_keys, confirmed=confirmed,
                                feedback=feedback, notes=notes, space=space, mode=mode, history=self.history,
                                windows=ob.windows, som=use_som, plan=plan_text, web_state=self._web_state,
                                utterances=utterances, prior_steps=prior_steps, memories=memories if turn == 1 else None,
                                monitors_info=ob.monitors_info,
                                ledger_text=self._ledger.compact() if self._ledger else "",
                                app_notes=app_notes.get_notes(ob.app),
                                installed_apps=apps_hint,
                                locked_app=(f"{self._locked_target[1]} — \"{self._locked_target[2][:60]}\"" if self._locked_target else ""))
            feedback = []
            images = [capture.annotate_som(f, ob.elements) if (use_som and ob.elements) else f.jpeg()]
            has_zoom = zoom is not None
            if zoom is not None:
                images.append(zoom)
                ctx += "\nThe second image is the zoomed region you asked to inspect."
                zoom = None
            for m in messages:  # 只给最新一轮带图，控制延迟和费用
                m.images = []
            # 保持高清视觉（high），仅在已有完整网页 DOM (w1..wN) 且无需看图找位置时用 auto
            detail = "auto" if (not has_zoom and self._web_state and "w5" in self._web_state) else "high"
            messages.append(Msg("user", ctx, images, image_detail=detail))
            messages[:] = messages[-12:]
            # system_prompt 保持静态以最大化命中服务端 Prefix/Prompt Cache（首 Token 延迟直降 50%+）
            sysp = system_prompt(space, elements=bool(el_lines), guide=mode == "guide",
                                 role=self.s.system_role, rules=self.s.action_rules,
                                 long_task=bool(self._ledger is not None or long_mode))

            # 生产者：流式读模型输出，逐行入队；首 Token 到达立即反馈
            q: queue.Queue = queue.Queue()
            raw: list[str] = []
            t_first = [0.0]

            def on_tok():
                if not t_first[0]:
                    t_first[0] = time.perf_counter()
                self.emit("state", {"state": "working", "text": "流式生成并执行中…"})

            def produce():
                try:
                    for line in lines_from(provider.stream(sysp, messages, stop), on_first_token=on_tok):
                        if not t_first[0]:
                            t_first[0] = time.perf_counter()
                        raw.append(line)
                        q.put(("line", line))
                        if stop.is_set():
                            break
                    q.put(("end", None))
                except Exception as e:  # noqa: BLE001
                    q.put(("error", e))

            threading.Thread(target=produce, daemon=True).start()

            done_summary = None
            n_cmds = 0
            end_turn = False
            exec_ms = 0.0
            acted_web = False
            acted_desktop = False
            self._web_dirty = False
            while True:
                try:
                    kind, val = q.get(timeout=0.1)
                except queue.Empty:
                    if stop.is_set():
                        return None
                    continue
                if kind == "end":
                    break
                if kind == "error":
                    if isinstance(val, ProviderError):
                        raise val
                    raise ProviderError(f"{provider.name}: {val}")
                if end_turn or stop.is_set():
                    continue  # 丢弃本轮剩余命令（被拒绝/已完成）
                try:
                    cmd = parse(val)
                except ParseError as e:
                    feedback.append(f"bad line {val[:40]!r}: {e}")
                    continue
                if cmd is None:
                    continue
                n_cmds += 1
                if cmd.verb == "done":
                    done_summary = cmd.args.get("text") or "完成"
                    end_turn = True
                    continue
                if cmd.verb == "inspect":
                    x, y = self._to_px(cmd.args["x"], cmd.args["y"], f, space)
                    w, h = self._to_px(cmd.args["w"], cmd.args["h"], f, space)
                    zoom = self._zoom(f, x, y, w, h)
                    confirmed.append(cmd.raw)
                    continue
                if cmd.verb == "think":
                    t_txt = cmd.args["text"]
                    if t_txt:
                        self.emit("step", {"desc": f"💭 {t_txt}", "raw": cmd.raw, "status": "info"})
                    continue
                if cmd.verb == "note":
                    nt = cmd.args["text"]
                    notes.append(nt)
                    if nt.startswith("@this ") and ob.app and ob.app != "Freefall":
                        app_notes.add_note(ob.app, nt[6:])
                    if self._ledger is not None:
                        ok_f, msg_f = self._ledger.add_note(nt)
                        if not ok_f:
                            feedback.append(msg_f)
                    continue
                if cmd.verb == "goal":
                    if self._ledger is None:
                        self._ledger = TaskLedger(goal=cmd.args["text"], max_turns=self.s.max_turns_long)
                    else:
                        self._ledger.set_goal(cmd.args["text"])
                    continue
                if cmd.verb == "constraint":
                    if self._ledger is None:
                        self._ledger = TaskLedger(goal=task, max_turns=self.s.max_turns_long)
                    self._ledger.add_constraint(cmd.args["text"])
                    continue
                if cmd.verb == "item_add":
                    if self._ledger is None:
                        self._ledger = TaskLedger(goal=task, max_turns=self.s.max_turns_long)
                    self._ledger.add_item(cmd.args["text"], cmd.args.get("expect", ""))
                    self.emit("step", {"desc": describe(cmd, {}), "raw": cmd.raw, "status": "ok"})
                    continue
                if cmd.verb in ("item_doing", "item_done", "item_block", "item_fail"):
                    if self._ledger is None:
                        self._ledger = TaskLedger(goal=task, max_turns=self.s.max_turns_long)
                    st_map = {"item_doing": "doing", "item_done": "done", "item_block": "blocked", "item_fail": "failed"}
                    if not self._ledger.set_item_status(cmd.args["ref"], st_map[cmd.verb], cmd.args.get("detail", "")):
                        feedback.append(f"Item #{cmd.args['ref']} not found in Task Ledger.")
                    else:
                        self.emit("step", {"desc": describe(cmd, {}), "raw": cmd.raw, "status": "ok"})
                    continue
                if cmd.verb == "fact":
                    if self._ledger is None:
                        self._ledger = TaskLedger(goal=task, max_turns=self.s.max_turns_long)
                    ok_f, msg_f = self._ledger.add_fact(cmd.args["key"], cmd.args["value"], cmd.args.get("source", "observed"), cmd.args.get("auth", False))
                    if not ok_f:
                        feedback.append(msg_f)
                    continue
                if cmd.verb == "todo":
                    if self._ledger is None:
                        self._ledger = TaskLedger(goal=task, max_turns=self.s.max_turns_long)
                    self._ledger.add_todo(cmd.args["text"])
                    self.emit("step", {"desc": describe(cmd, {}), "raw": cmd.raw, "status": "ok"})
                    continue
                if cmd.verb == "check":
                    if self._ledger is None:
                        self._ledger = TaskLedger(goal=task, max_turns=self.s.max_turns_long)
                    self._ledger.check_todo(cmd.args["text"])
                    self.emit("step", {"desc": describe(cmd, {}), "raw": cmd.raw, "status": "ok"})
                    continue
                if cmd.verb == "ask":
                    q_txt = cmd.args["question"]
                    opts = cmd.args.get("options") or []
                    prev_ans = self._ledger.answered_before(q_txt) if self._ledger else None
                    if prev_ans is not None:
                        feedback.append(f"Already answered earlier ({q_txt!r} -> {prev_ans!r}); do NOT ask again.")
                        continue
                    if ask_count >= 5:
                        feedback.append("Ask limit (5) reached for this task. Choose the best option based on current facts and state your assumption in summary.")
                        continue
                    ask_count += 1
                    if mode == "dry-run":
                        assumed = opts[0] if opts else "默认方案"
                        feedback.append(f"[dry-run] Question {q_txt!r} not blocking; assumed {assumed!r}.")
                        self.emit("step", {"desc": f"[演练提问] {q_txt}（假设选：{assumed}）", "raw": cmd.raw, "status": "ok"})
                        continue
                    if not self.s.ask_enabled:
                        feedback.append("Ask is disabled in settings; proceed or block the item if essential info is missing.")
                        continue
                    self.emit("state", {"state": "paused", "text": f"等待你的选择：{q_txt[:24]}"})
                    ans = self.ask_fn(q_txt, opts) if self.ask_fn else None
                    if stop.is_set() or ans is None:
                        if self._ledger:
                            self._ledger.save()
                        self.cancel("已取消问答")
                        return None
                    if self._ledger is not None:
                        self._ledger.add_answer(q_txt, ans, opts)
                        self._ledger.save()
                    else:
                        notes.append(f"用户回答 {q_txt}: {ans}")
                    feedback.append(f"User answered {q_txt!r}: {ans!r}. Proceed accordingly.")
                    if self._web_state:
                        try:
                            from freefall_win.browser.cdp import get_browser
                            br = get_browser()
                            self._web_state = self._fmt_web(br.snapshot(), br.tabs())
                        except Exception:
                            pass
                    self.emit("step", {"desc": f"你选择/回答了：{ans}", "raw": cmd.raw, "status": "ok"})
                    self.emit("state", {"state": "working", "text": "继续执行"})
                    end_turn = True
                    continue
                if cmd.verb == "next":
                    record["next_items"] = cmd.args.get("items") or []
                    continue
                t_ex = time.perf_counter()
                if cmd.verb.startswith("web_"):
                    acted_web = True
                elif cmd.verb not in ("say", "wait"):
                    acted_desktop = True
                res = self._execute(cmd, ob, space, gate, confirmed, feedback, record)
                exec_ms += (time.perf_counter() - t_ex) * 1000
                if res in ("denied", "stale", "error"):
                    end_turn = True  # 让模型看新画面重新规划
                if stop.is_set():
                    return None

            raw_text = "\n".join(raw)
            if raw_text:
                recent_turn_cmds.append(raw_text)
                recent_turn_cmds = recent_turn_cmds[-6:]
            if raw_text and (raw_text == last_turn_raw or recent_turn_cmds.count(raw_text) >= 2):
                repeat_turns += 1
                if repeat_turns >= 1:
                    feedback.append(
                        f"You repeated {raw_text!r} with no progress (loop detected). STOP clicking the same spot/avatar! "
                        "If looking for a contact/item not visible in Elements #N, use the \"搜索\" (Search) box #N and type the name, "
                        "or check for blocking popups / switch desktop ↔ web."
                    )
            else:
                last_turn_raw = raw_text
                repeat_turns = 0
            messages.append(Msg("assistant", raw_text or "(no commands)"))
            t_end = time.perf_counter()
            self._log("runs.jsonl", {
                "t": time.time(), "turn": turn, "provider": provider.name, "capture_ms": round(f.capture_ms, 1),
                "observe_ms": round(ob.uia_ms, 1), "elements": len(ob.elements),
                "first_line_ms": round((t_first[0] - t_turn) * 1000, 1) if t_first[0] else None,
                "exec_ms": round(exec_ms, 1), "turn_ms": round((t_end - t_turn) * 1000, 1), "cmds": n_cmds})
            self.emit("timing", {"turn": turn, "first_line_ms": (t_first[0] - t_turn) * 1000 if t_first[0] else 0,
                                 "turn_ms": (t_end - t_turn) * 1000, "elements": len(ob.elements)})

            if self._ledger is not None:
                cur_fp = self._ledger.state_fingerprint()
                if cur_fp == last_fp and n_cmds == 0:
                    stale_ledger_turns += 1
                    if stale_ledger_turns >= 5:
                        self._ledger.save()
                        sc = self._ledger.checkpoint_score()
                        self.emit("error", {"text": f"长任务连续 5 轮无进展，已保存进度 {sc['passed']}/{sc['total']} 项"})
                        return None
                else:
                    last_fp = cur_fp
                    stale_ledger_turns = 0
                self._ledger.save()

            if done_summary is not None:
                if self._ledger is not None and self.s.verify_done and mode not in ("dry-run", "guide"):
                    if not self._ledger.items and confirmed:
                        for idx, st in enumerate(confirmed[-8:], 1):
                            self._ledger.add_item(st[:50])
                            self._ledger.set_item_status(str(idx), "done", "已执行")
                    v_ok, v_msg = self._run_verify_gate(provider, space, stop)
                    if not v_ok:
                        feedback.append(f"Verification Gate failed: {v_msg}. Fix the discrepancies and verify again.")
                        done_summary = None
                if done_summary is not None:
                    if self._ledger is not None:
                        self._ledger.verified_done = True
                        self._ledger.completed = True
                        self._ledger.save()
                        sc = self._ledger.checkpoint_score()
                        record["checkpoints"] = sc
                        record["ledger"] = sc
                    if acted_web:
                        from freefall_win.browser.cdp import get_browser
                        get_browser().set_control_indicator(True, f"freefall-win · 已完成：{done_summary[:22]}")
                    if self.s.workflow_memory and not self.s.private_app and mode not in ("dry-run", "guide") and confirmed:
                        if self._ledger is not None and len(confirmed) > 10:
                            memory.record_long_template(task, last_app, [it.text for it in self._ledger.items], done_summary)
                        else:
                            memory.record_success(task, last_app, confirmed, done_summary)
                    self.emit("done", {"text": done_summary})
                    return done_summary
            if self._web_dirty and mode not in ("dry-run", "guide"):
                from freefall_win.browser.cdp import get_browser
                br = get_browser()
                self._web_state = self._fmt_web(br.snapshot(), br.tabs())
                self._web_dirty = False
            if mode == "guide" and zoom is None:
                self.emit("done", {"text": "已讲解"})
                return "已讲解"
            if n_cmds == 0:
                empty_turns += 1
                feedback.append("Your last reply had no valid command lines. Reply with command lines only.")
                if empty_turns >= 2:
                    raise ProviderError("模型没有给出可执行的命令")
            else:
                empty_turns = 0
            if mode not in ("dry-run", "guide") and not (acted_web and not acted_desktop):
                self.emit("state", {"state": "working", "text": "等待画面稳定"})
                capture.wait_settled(win32.working_monitor(), max_s=0.28, stop=self.stop)
        if self._ledger is not None:
            self._ledger.save()
            sc = self._ledger.checkpoint_score()
            record["ledger"] = sc
            self.emit("error", {"text": f"达到最大步数 {max_turns}，已保存台账进度 {sc['passed']}/{sc['total']} 项（可恢复）"})
        else:
            self.emit("error", {"text": f"达到最大步数 {max_turns}，已停止"})
        return None

    def _run_verify_gate(self, provider: Provider, space: str, stop: threading.Event) -> tuple[bool, str]:
        """独立完成前验证门（最多 3 轮）：确定性 expect 硬校验 + 模型逐项 verdict 复核。"""
        assert self._ledger is not None
        self.emit("step", {"desc": "完成前验证门：独立复核真实界面与台账…", "raw": "verify", "status": "run"})
        for _vturn in range(1, 4):
            if stop.is_set():
                return False, "stopped"
            ob = self.observe()
            det = run_deterministic_checks(self._ledger, elements=ob.elements, web_text=self._web_state)
            det_failed = {iid: reason for iid, ok, reason in det if not ok}
            det_lines = [f"Item #{iid} deterministic check: {'PASS' if ok else 'FAIL'} ({reason})" for iid, ok, reason in det]
            f = ob.frame
            el_lines = [x for x in (self._fmt_el(e, f, space) for e in ob.elements) if x]
            ctx = build_context(
                task=self._ledger.goal, width=f.width, height=f.height, turn=_vturn, max_turns=3,
                app=ob.app, title=ob.title, cursor=None, elements=el_lines, held=[], confirmed=[],
                feedback=det_lines, notes=[], space=space, mode="verify", history=[],
                windows=ob.windows, som=False, web_state=self._web_state, ledger_text=self._ledger.compact(),
            )
            img = f.jpeg()
            verdicts = {}
            for line in lines_from(provider.stream(VERIFY_GATE_PROMPT, [Msg("user", ctx, [img])], stop)):
                try:
                    c = parse(line)
                except ParseError:
                    continue
                if not c:
                    continue
                if c.verb == "verdict":
                    ref = c.args["ref"]
                    passed = bool(c.args["passed"])
                    detail = c.args.get("detail", "")
                    # 硬证据不可翻案：确定性检查 FAIL 的项强制 fail
                    if ref.isdigit() and int(ref) in det_failed:
                        passed = False
                        detail = det_failed[int(ref)]
                    verdicts[ref] = (passed, detail)
                elif c.verb == "item_done":
                    self._ledger.set_item_status(c.args["ref"], "done", c.args.get("detail", ""))
            # 若模型未发 verdict，且确定性检查无 fail 且无 pending 项，放行
            fails = [f"#{r}: {d}" for r, (ok, d) in verdicts.items() if not ok]
            for iid, reason in det_failed.items():
                if str(iid) not in verdicts:
                    fails.append(f"#{iid}: {reason}")
            if not fails and (verdicts or not self._ledger.pending_items()):
                self.emit("step", {"desc": "验证门通过：所有检查点已核实", "raw": "verify", "status": "ok"})
                return True, "ok"
            for r, (ok, d) in verdicts.items():
                if not ok:
                    self._ledger.set_item_status(r, "pending", d)
            if fails:
                self.emit("step", {"desc": f"验证门发现差异：{'; '.join(fails[:2])}", "raw": "verify", "status": "failed"})
                return False, "; ".join(fails)
        return False, "验证轮未通过"

    # ------------------------------------------------------------ 执行单条命令
    def _execute(self, cmd: Command, ob: Observation, space: str, gate: SafetyGate,
                 confirmed: list[str], feedback: list[str], record: dict) -> str:
        f = ob.frame
        els = {e.id: e for e in ob.elements}
        v, a = cmd.verb, cmd.args
        desc = describe(cmd, els)
        ex = self.executor

        if v == "say":
            self.emit("say", {"text": a["text"]})
            confirmed.append(cmd.raw)
            return "ok"
        if v == "wait":
            cond = a.get("cond")
            if cond in ("for", "gone") and not ex.dry:
                terms = [t.strip().lower() for t in (a.get("target") or "").split("|") if t.strip()]
                deadline = time.perf_counter() + a["ms"] / 1000
                self.emit("state", {"state": "working", "text": desc})
                matched = False
                while time.perf_counter() < deadline and not self.stop.is_set():
                    cur_hwnd = win32.foreground_window()
                    cur_els = uia.elements(cur_hwnd) if cur_hwnd else []
                    blob = " ".join(f"{e.name} {e.value}".lower() for e in cur_els)
                    has_any = any(t in blob for t in terms)
                    if (cond == "for" and has_any) or (cond == "gone" and not has_any):
                        matched = True
                        break
                    self.stop.wait(0.09)
                if matched:
                    feedback.append(f"{cmd.raw}: condition satisfied")
                else:
                    feedback.append(f"{cmd.raw}: timed out after {a['ms']}ms")
            else:
                self.stop.wait(a["ms"] / 1000)
            confirmed.append(cmd.raw)
            return "ok"
        if v in INK:
            self.emit("ink", self._ink(cmd, f, space, els))
            confirmed.append(cmd.raw)
            return "ok"

        # 解析目标坐标与元素
        el = els.get(a.get("id")) if "id" in a else None
        if v.startswith("el_") and el is None:
            feedback.append(f"{cmd.raw}: no element #{a.get('id')}")
            return "error"
        pt = None
        if v in ("move", "click", "double", "scroll"):
            pt = f.to_screen(*self._to_px(a["x"], a["y"], f, space))
        elif v == "drag":
            pt = f.to_screen(*self._to_px(a["x1"], a["y1"], f, space))
        elif el is not None:
            pt = el.center
        elif v == "locate":
            from freefall_win.providers import grounder
            self.emit("state", {"state": "working", "text": f"精确定位「{a['target'][:16]}」…"})
            gr = grounder.ground(a["target"], f, self.s)
            if gr is None:
                feedback.append(f"{cmd.raw}: grounder could not locate {a['target']!r}")
                self.emit("step", {"text": desc, "raw": cmd.raw, "status": "failed", "reason": "未定位到目标"})
                return "error"
            pt = (gr.screen_x, gr.screen_y)

        # 安全门
        target_role, target_name = "", ""
        if el is not None:
            target_role, target_name = el.role, el.name
        elif v in ("click", "double", "locate") and pt:
            target_role, target_name = uia.element_at(*pt)
        focus_role, focus_pw = "", False
        if v in ("type", "press"):
            focus_role, _n, focus_pw = uia.focused()
        elif v == "el_type" and el is not None:
            focus_role, focus_pw = el.role, el.password
        verdict = gate.check(cmd, target_name=target_name, target_role=target_role,
                             focus_role=focus_role, focus_password=focus_pw)
        step = {"text": desc, "raw": cmd.raw, "status": "run"}
        if verdict.action == "deny":
            feedback.append(f"{cmd.raw}: refused ({verdict.reason})")
            self.emit("step", {**step, "status": "denied", "reason": verdict.reason})
            record["steps"].append({**step, "status": "denied"})
            return "denied"
        if verdict.action == "confirm":
            if ex.dry:
                feedback.append(f"{cmd.raw}: would ask the user ({verdict.reason})")
            else:
                self.emit("state", {"state": "paused", "text": "等待你确认"})
                if pt:
                    self.emit("target", {"x": pt[0], "y": pt[1], "label": desc})
                if not self.confirm(desc, verdict.reason):
                    feedback.append(f"{cmd.raw}: the user declined ({verdict.reason})")
                    self.emit("step", {**step, "status": "denied", "reason": "你取消了"})
                    record["steps"].append({**step, "status": "declined"})
                    return "denied"
                if self.stop.is_set():
                    return "stopped"

        # 伴随光标先飞过去
        self.emit("state", {"state": "working", "text": desc})
        if pt:
            self.emit("target", {"x": pt[0], "y": pt[1], "label": desc})
        # 动作前采集局部像素与全屏 96x54 CV 矩阵用于即时自验证
        verify = bool(self.s.verify_actions and not ex.dry and pt and v in ("el_press", "el_type", "click"))
        before_patch = capture.grab_patch(*pt) if verify else None
        before_cv = capture.grab_cv_frame(self._forced_monitor or win32.working_monitor()) if verify else None
        before_hwnd = win32.foreground_window() if (verify or v in ("open", "focus_window")) else 0

        self.emit("step", step)
        try:
            res = self._do(cmd, f, space, el, pt, focus_pw=focus_pw, feedback=feedback)
            # 动作后即时验证与自动降级纠错
            if verify and res == "ok" and before_patch is not None:
                time.sleep(0.035)
                after_patch = capture.grab_patch(*pt)
                changed = (win32.foreground_window() != before_hwnd) or capture.patch_changed(before_patch, after_patch)
                if not changed and before_cv is not None:
                    cv_res = capture.cv_diff(before_cv, capture.grab_cv_frame(self._forced_monitor or win32.working_monitor()))
                    if cv_res.get("changed"):
                        changed = True
                        feedback.append(f"[CV: screen changed ({cv_res['changed_tiles']}/48 tiles)]")
                if not changed:
                    if v == "el_press" and el is not None:
                        ex.click(*el.center)
                        time.sleep(0.04)
                        changed = (win32.foreground_window() != before_hwnd) or capture.patch_changed(before_patch, capture.grab_patch(*pt))
                    elif v == "el_type" and el is not None and not el.password:
                        ex.click(*el.center)
                        time.sleep(0.03)
                        ex.type_text(a["text"], allow_paste=True)
                        time.sleep(0.04)
                        changed = capture.patch_changed(before_patch, capture.grab_patch(*pt))
                    if not changed:
                        hint = " — if target is custom-drawn/icon, try locate \"visual description\" or scroll" if v == "click" else ""
                        feedback.append(f"{cmd.raw}: executed but no visible UI change detected at target{hint}")
            elif v in ("open", "focus_window") and res == "ok" and not ex.dry:
                # 等待新窗口真正激活就绪，避免下一轮截屏仍停留在旧窗口或启动动画上
                deadline = time.perf_counter() + (0.65 if v == "open" else 0.25)
                while time.perf_counter() < deadline and not self.stop.is_set():
                    cur_hwnd = win32.foreground_window()
                    if cur_hwnd and cur_hwnd != before_hwnd:
                        break
                    time.sleep(0.04)
        except uia.StaleTarget as e:
            feedback.append(f"{cmd.raw}: stale ({e})")
            res = "stale"
        except Exception as e:  # noqa: BLE001
            feedback.append(f"{cmd.raw}: failed ({type(e).__name__}: {e})")
            res = "error"
        status = "ok" if res in ("ok",) or res.startswith("将") else "failed"
        if isinstance(res, str) and res.startswith("error"):
            feedback.append(f"{cmd.raw}: {res}")
            status, res = "failed", "error"
        self.emit("step", {**step, "status": status})
        record["steps"].append({**step, "status": status})
        if status == "ok":
            confirmed.append(cmd.raw)
            self._recent_steps.append(f"{desc} ({cmd.raw})")
            self._recent_steps = self._recent_steps[-10:]
        return res if status == "failed" else "ok"

    def _do(self, cmd: Command, f, space, el, pt, *, focus_pw: bool = False, feedback: list[str] | None = None) -> str:
        v, a, ex = cmd.verb, cmd.args, self.executor
        if v == "move":
            return ex.move(*pt)
        if v == "click":
            return ex.click(*pt, a["button"], a["count"])
        if v == "double":
            return ex.click(*pt, "left", 2)
        if v == "drag":
            p2 = f.to_screen(*self._to_px(a["x2"], a["y2"], f, space))
            return ex.drag(*pt, *p2)
        if v == "scroll":
            dx, dy = a["dx"], a["dy"]
            if space == "norm1000":  # 统一换算为截图像素
                dx, dy = dx * f.width / 1000, dy * f.height / 1000
            return ex.scroll(*pt, dx, dy)
        if v == "type":
            if self.s.input_mode == "replace" and not focus_pw:
                ex.press(["ctrl", "a"])
                time.sleep(0.012)
                ex.press(["backspace"])
                time.sleep(0.012)
            return ex.type_text(a["text"], allow_paste=not focus_pw)
        if v == "press":
            return ex.press(a["keys"])
        if v == "hold":
            return ex.mouse_hold(a.get("button", "left")) if a["key"] == "mouse" else ex.hold(a["key"])
        if v == "release":
            return ex.mouse_release() if a["key"] == "mouse" else ex.release(a["key"])
        if v == "open":
            return ex.open(a["target"])
        if v == "focus_window":
            res = ex.focus_window(a["target"])
            if res == "ok":
                fg = win32.foreground_window()
                if fg:
                    self._forced_monitor = win32.monitor_for_hwnd(fg)
                    self.emit("window", {"hwnd": fg, "title": win32.window_title(fg)})
                if feedback is not None:
                    feedback.append(f"Window {a['target']!r} is now focused; do not call focus_window again, proceed with the next UI action.")
            return res
        if v == "focus_screen":
            m = win32.find_monitor(a["target"])
            if m is None:
                return f"error: 未找到屏幕「{a['target']}」"
            self._forced_monitor = m
            if not ex.dry:
                ex.move(m.left + m.width // 2, m.top + m.height // 2)
            if feedback is not None:
                feedback.append(f"Switched capture screen to {win32.monitor_label(m)} ({m.width}x{m.height}).")
            return "ok"
        if v == "clipboard":
            if a["text"] is None:
                val = win32.clipboard_get()[:1200]
                if feedback is not None:
                    feedback.append(f"Clipboard content: {val!r}")
                return "ok"
            if ex.dry:
                return f"将写入剪贴板 {len(a['text'])} 字符"
            return "ok" if win32.clipboard_set(a["text"]) else "error: 写入剪贴板失败"
        if v == "el_press":
            if ex.dry:
                return f"将按下 #{el.id}"
            how = uia.press(el)
            if not how:
                return ex.click(*el.center)
            return "ok"
        if v == "el_type":
            if ex.dry:
                return f"将在 #{el.id} 输入"
            replace = (self.s.input_mode == "replace")
            if ex.mode == "background" and not el.password and (replace or not el.value):
                try:
                    if uia.set_value(el, a["text"]):
                        return "ok"
                except Exception:
                    pass
            # 对 Electron / ChatGPT / 浏览器富文本框，点击中心聚焦；append 模式移到末尾追加，replace 模式全选清空
            clicked = False
            try:
                uia.focus(el)
            except Exception:
                ex.click(*el.center)
                clicked = True
            if not clicked and ex.mode == "drive":
                ex.click(*el.center)
            time.sleep(0.025)
            if not el.password:
                if replace:
                    ex.press(["ctrl", "a"])
                    time.sleep(0.012)
                    ex.press(["backspace"])
                    time.sleep(0.012)
                else:
                    ex.press(["ctrl", "end"])
                    time.sleep(0.01)
            return ex.type_text(a["text"], allow_paste=not el.password)
        if v == "el_focus":
            if ex.dry:
                return "将聚焦"
            uia.focus(el)
            return "ok"
        if v == "locate":
            act = a.get("action", "left")
            if act == "double":
                return ex.click(*pt, "left", 2)
            return ex.click(*pt, act if act in ("left", "right", "middle") else "left", 1)
        if v.startswith("web_"):
            return self._do_web(v, a, ex, feedback)
        return f"error: unsupported {v}"

    def _fmt_web(self, snap: dict, tabs: list[dict] | None = None) -> str:
        if not snap or not snap.get("url"):
            return ""
        els = "\n".join(snap.get("elements") or [])
        txt = (snap.get("text") or "")[:900]
        tab_line = ""
        if tabs and len(tabs) > 1:
            items = [f"{'*' if t.get('active') else ''}[{t['index']}] {t.get('title') or t.get('url', '')[:40]}" for t in tabs[:10]]
            tab_line = "Open tabs: " + " | ".join(items) + "\n"
        return f"{tab_line}Title: {snap.get('title', '')}\nURL: {snap.get('url', '')}\nWeb elements:\n{els or '(none)'}\nPage text snippet:\n{txt}"

    def _do_web(self, v: str, a: dict, ex: Executor, feedback: list[str] | None) -> str:
        from freefall_win.browser.cdp import get_browser
        if ex.dry and v not in ("web_read", "web_tabs"):
            return f"将执行网页操作 {v}"
        br = get_browser()
        if v == "web_tabs":
            tabs = br.tabs()
            if not tabs and feedback is not None:
                feedback.append("No active CDP web tabs; call web open \"https://...\" first.")
            elif feedback is not None:
                desc = "; ".join(f"{'*' if t.get('active') else ''}[{t['index']}] {t['title'][:40]} ({t['url'][:60]})" for t in tabs)
                feedback.append(f"Browser tabs: {desc}")
            return "ok"
        if v == "web_tab":
            snap = br.select_tab(a["query"])
            br.set_control_indicator(True, f"freefall-win · 已切换至「{(snap.get('title') or a['query'])[:18]}」")
            self._web_state = self._fmt_web(snap, br.tabs())
            self._web_dirty = False
            return "ok"
        if v == "web_open":
            br.set_control_indicator(True, f"freefall-win · 正在打开 {a['url'][:28]}")
            snap = br.open_url(a["url"])
            br.set_control_indicator(True, f"freefall-win · 已打开「{(snap.get('title') or a['url'])[:18]}」")
            self._web_state = self._fmt_web(snap, br.tabs())
            self._web_dirty = False
            return "ok"
        if v == "web_read":
            snap = br.snapshot()
            if snap and snap.get("url"):
                br.set_control_indicator(True, f"freefall-win · 正在读取「{(snap.get('title') or '当前页面')[:16]}」")
            self._web_state = self._fmt_web(snap, br.tabs())
            self._web_dirty = False
            if not self._web_state and feedback is not None:
                feedback.append("No active CDP web page; call web open \"https://...\" first.")
            return "ok"
        if v == "web_click":
            br.set_control_indicator(True, f"freefall-win · 正在点击 {a['target'][:16]}")
            res = br.click(a["target"])
            if res == "ok":
                self._web_dirty = True
            return res
        if v == "web_type":
            br.set_control_indicator(True, f"freefall-win · 正在输入「{a['text'][:16]}」")
            res = br.type_text(a["target"], a["text"], submit=a.get("submit", False), replace=(self.s.input_mode == "replace"))
            if res == "ok":
                self._web_dirty = True
            return res
        if v == "web_scroll":
            br.set_control_indicator(True, f"freefall-win · 正在滚动页面 ({a.get('direction', 'down')})")
            res = br.scroll(a.get("direction", "down"))
            if res == "ok":
                self._web_dirty = True
            return res
        if v == "web_wait":
            br.set_control_indicator(True, f"freefall-win · 正在等待「{a['target'][:16]}」")
            res = br.wait_for(a["target"])
            if res == "ok":
                self._web_dirty = True
            return res
        if v == "web_key":
            br.set_control_indicator(True, f"freefall-win · 正在按键 {a['key']}")
            res = br.press_key(a["key"])
            if res == "ok":
                self._web_dirty = True
            return res
        if v == "web_back":
            br.set_control_indicator(True, "freefall-win · 正在返回上一页")
            res = br.back()
            if res == "ok":
                self._web_dirty = True
            return res
        return f"error: unsupported {v}"

    def _emit_next_suggestions(self, task: str, summary: str, confirmed: list[str], model_next: list[str]) -> None:
        try:
            app, title = win32.active_app()
            items = intent_fast.suggest_next(
                task=task, summary=summary, app=app, title=title,
                web_url=next((ln[5:] for ln in self._web_state.splitlines() if ln.startswith("URL: ")), ""),
                confirmed=confirmed, model_next=model_next,
            )
            self.emit("suggestions", {"items": items})
        except Exception:
            pass

    def _understand_intent(self, task: str, provider: Provider) -> str:
        """前置纯文本意图理解：清理口语标点、识别目标应用/精确输入文本/是否提交、拆解为清晰步骤。"""
        try:
            wins = [f"{p}: {t}" if p else t for _h, p, t in win32.list_windows(12)]
            apps = [name for name, _aid in installed_apps()[:40]]
            ctx = build_intent_context(task, wins, apps)
            out = "".join(provider.stream(INTENT_PROMPT, [Msg("user", ctx)], self.stop)).strip()
            return out[:800]
        except Exception:
            return ""

    def run_lines(self, lines: list[str], *, task: str = "live") -> list[dict]:
        """直接执行一组 Freefall 命令行（供 Live 实时模式和 MCP 服务器调用，走同一套安全门和模式）。"""
        ob = self.observe()
        gate = SafetyGate(self.s.mode, self.s.confirmations, task, full_access=self.s.full_access)
        self.executor.mode = self.s.mode
        confirmed: list[str] = []
        feedback: list[str] = []
        rec = {"steps": []}
        out = []
        for raw in lines:
            try:
                cmd = parse(raw)
            except ParseError as e:
                out.append({"raw": raw, "status": "error", "detail": str(e)})
                continue
            if cmd is None:
                continue
            res = self._execute(cmd, ob, "pixels", gate, confirmed, feedback, rec)
            out.append({"raw": raw, "status": res, "feedback": feedback[-1] if feedback else ""})
            if res in ("denied", "stopped"):
                break
        return out

    # ------------------------------------------------------------ 坐标与辅助
    @staticmethod
    def _to_px(x: float, y: float, f, space: str) -> tuple[float, float]:
        if space == "norm1000":
            return x * f.width / 1000, y * f.height / 1000
        return x, y

    @staticmethod
    def _to_space(p: tuple[int, int], f, space: str) -> tuple[int, int]:
        if space == "norm1000":
            return round(p[0] * 1000 / f.width), round(p[1] * 1000 / f.height)
        return p

    def _fmt_el(self, e: uia.Element, f, space: str) -> str:
        c = f.from_screen(*e.center)
        if c is None:
            return ""
        if space == "norm1000":
            x = round((e.center[0] - f.left) * 1000 / f.src_w)
            y = round((e.center[1] - f.top) * 1000 / f.src_h)
        else:
            x, y = c
        s = f'#{e.id} {e.role} "{e.name}"'
        if getattr(e, "focused", False):
            s += " [FOCUSED]"
        if e.password:
            s += " (password)"
        elif e.value:
            s += f' value="{e.value[:40]}"'
        return s + f" @{x},{y}"

    def _zoom(self, f, x, y, w, h) -> bytes | None:
        import io
        try:
            img = capture.crop_zoom(f, x, y, w, h)
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=85)
            return buf.getvalue()
        except Exception:
            return None

    def _ink(self, cmd: Command, f, space: str, els: dict) -> dict:
        v, a = cmd.verb, cmd.args

        def sp(x, y):
            return f.to_screen(*self._to_px(x, y, f, space))

        if v == "el_point":
            e = els.get(a["id"])
            if e is None:
                return {"kind": "none"}
            return {"kind": "point", "x": e.center[0], "y": e.center[1], "label": a.get("label", "")}
        if v == "point":
            x, y = sp(a["x"], a["y"])
            return {"kind": "point", "x": x, "y": y, "label": a.get("label", "")}
        if v == "circle":
            x, y = sp(a["x"], a["y"])
            r = a["r"] * (f.width / 1000 if space == "norm1000" else 1) * f.scale()
            return {"kind": "circle", "x": x, "y": y, "r": r}
        if v == "arrow":
            x1, y1 = sp(a["x1"], a["y1"])
            x2, y2 = sp(a["x2"], a["y2"])
            return {"kind": "arrow", "x1": x1, "y1": y1, "x2": x2, "y2": y2}
        if v == "highlight":
            x1, y1 = sp(a["x"], a["y"])
            x2, y2 = sp(a["x"] + a["w"], a["y"] + a["h"])
            return {"kind": "highlight", "x": x1, "y": y1, "w": x2 - x1, "h": y2 - y1}
        return {"kind": "clear"}

    def _log(self, name: str, obj: dict) -> None:
        if self.s.private_app and name == "history.jsonl":
            return
        try:
            line = redact_secrets(json.dumps(obj, ensure_ascii=False))
            with open(data_dir() / name, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except Exception:
            pass
