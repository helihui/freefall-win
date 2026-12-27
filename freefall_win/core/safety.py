"""安全门：每条命令执行前 allow / confirm / deny。

1. 硬拒绝：输入危险命令文本（format、del /s、rm -rf、Remove-Item、iex……）；引导模式拒绝一切动作。
2. 必须确认：Shift+Delete（永久删除）、往密码框里输入、多行文本（中途会按回车）。
3. 风险判断：点击/按下的目标元素（通过 UIA 读取坐标处真实控件名）若是“发送/删除/支付/购买/提交…”
   就确认；任务本身是“发送/支付”类时，按回车也确认。其余照常执行，不打扰你。
关闭确认（设置里）后 confirm 一律放行，但硬拒绝始终有效。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from freefall_win.agent.commands import ACTING, Command

DENY_UNIX = re.compile(
    r"(rm\s+-[a-z]*r[a-z]*f|rm\s+-[a-z]*f[a-z]*r|\bsudo\b|\bmkfs\b|\bdd\s+if=|:\(\)\s*\{|"
    r"curl[^|]*\|\s*(ba|z)?sh|wget[^|]*\|\s*(ba|z)?sh)", re.I)
DENY_WIN = re.compile(
    r"""(?:^|[;&|({'\r\n"]|\b(?:cmd|powershell|pwsh)(?:\.exe)?\s+(?:[/-]\w+\s+)*)\s*
        @?(?:(?:[a-z]:)?[\\/\w.-]*[\\/])?
        (?:
            (?:del|erase|rd|rmdir|deltree|diskpart|shutdown|taskkill|bcdedit|cipher\s+/w|
               remove-item|ri|rm|clear-disk|initialize-disk|format-volume|remove-partition|
               remove-volume|stop-computer|restart-computer|stop-process|invoke-expression|iex)
               (?:\.exe)?(?=[\s/;"']|$)
          | format(?:\.com|\.exe)?\s+(?:[a-z]:|/)
          | sc(?:\.exe)?\s+delete\b
          | reg(?:\.exe)?\s+(?:delete|import|restore)\b
          | vssadmin(?:\.exe)?\s+delete\b
          | (?:powershell|pwsh)(?:\.exe)?\s+(?:-\w+\s+)*-e(?:nc(?:odedcommand)?)?\s
        )""", re.I | re.X)

# 高风险按钮/菜单名：仅当目标名本身是简短动作词，或以高风险动词开头时才拦截，
# 避免误伤「Codex 构建、调试和发布」「发布说明」这类应用/模式导航项。
RISKY_TARGET = re.compile(
    r"^(?:确认|立即|永久|彻底|一键|确定)?\s*"
    r"(?:send(?:\s+message|\s+email|\s+now)?|submit|post|publish|tweet|reply\s+all|"
    r"delete(?:\s+all|\s+forever)?|remove|pay(?:\s+now)?|payment|purchase|buy(?:\s+now)?|"
    r"checkout|place\s+order|transfer|uninstall|erase|empty\s+trash|wipe|format|"
    r"发送|发表|发布|提交|删除|移除|彻底删除|清空|支付|付款|购买|下单|结算|转账|卸载|格式化|退款)"
    r"(?:\s*(?:消息|邮件|订单|文件|内容|评论|帖子|now|all))?$",
    re.I,
)
SEND_TASK = re.compile(
    r"(\bsend\b|\bemail\b|\bmessage\b|\breply\b|\bpost\b|\bpay\b|\bbuy\b|\border\b|\bsubmit\b|"
    r"发送|发给|发消息|回复|发布|支付|付款|购买|下单|提交|转账)", re.I)


@dataclass
class Verdict:
    action: str          # allow | confirm | deny
    reason: str = ""


class SafetyGate:
    def __init__(self, mode: str = "drive", confirmations: bool = True, task: str = "",
                 full_access: bool = False, ledger_summary: str = ""):
        self.mode = mode
        self.confirmations = confirmations
        self.task = task
        self.full_access = full_access
        self.ledger_summary = ledger_summary

    def check(self, cmd: Command, *, target_name: str = "", target_role: str = "",
              focus_role: str = "", focus_password: bool = False) -> Verdict:
        if self.full_access and not (self.mode == "guide" and cmd.verb in ACTING):
            return Verdict("allow", "完全访问模式已放行")
        v = self._check(cmd, target_name, target_role, focus_role, focus_password)
        if v.action == "confirm" and self.ledger_summary:
            v = Verdict("confirm", f"{v.reason}（台账：{self.ledger_summary}）")
        if v.action == "confirm" and not self.confirmations:
            return Verdict("allow", v.reason + "（确认已关闭）")
        return v

    def _check(self, cmd, target_name, target_role, focus_role, focus_password) -> Verdict:
        if self.mode == "guide" and cmd.verb in ACTING:
            return Verdict("deny", "引导模式不操作电脑")
        if cmd.verb in ("type", "el_type"):
            text = cmd.args["text"]
            if DENY_UNIX.search(re.sub(r"\\(?=[A-Za-z0-9])", "", text)) or DENY_WIN.search(text):
                return Verdict("deny", "危险的命令文本")
            if focus_password:
                return Verdict("confirm", "向密码框输入凭据")
            if ("\n" in text or "\r" in text) and focus_role != "document":
                return Verdict("confirm", "多行文本会按下回车（可能直接发送）")
        if cmd.verb == "press":
            keys = set(cmd.args["keys"])
            if {"shift", "delete"} <= keys:
                return Verdict("confirm", "Shift+Delete 永久删除")
            if keys == {"alt", "f4"}:
                return Verdict("allow")
            if "enter" in keys and SEND_TASK.search(self.task) and focus_role in ("edit", "document", "combobox", ""):
                return Verdict("confirm", "回车可能会发送/提交")
        if cmd.verb in ("click", "double", "el_press", "web_click", "locate") or (cmd.verb == "hold" and cmd.args.get("key") == "mouse"):
            tname = target_name or str(cmd.args.get("target", ""))
            if tname and RISKY_TARGET.search(tname):
                return Verdict("confirm", f"终点步确认：目标是「{tname[:30]}」")
        if cmd.verb == "web_type" and cmd.args.get("submit") and SEND_TASK.search(self.task):
            return Verdict("confirm", "终点步确认：网页表单提交")
        return Verdict("allow")
