"""本地极速语义处理（<1ms，零 LLM 开销）：
1. merge_utterances / UtteranceCombiner：
   一句话停顿不超过 2 秒时像输入法一样自动合并为完整的一句话（智能处理标点、连接词与重复边界字）。
2. suggest_next：
   结合当前前台应用、网页状态、刚完成的任务与可见控件，瞬间推理出 3 个最可能的“下一步意图”选项供用户点击或语音选择。
"""
from __future__ import annotations

import re

_CHOICE_RE = re.compile(
    r"^(?:选|选择|点|点击|执行|第|\s)*([123一二三])\s*(?:个|项|号|步)?(?:选项|建议)?[。！!.,，\s]*$"
)


def parse_choice_index(text: str) -> int | None:
    """识别用户说“第一个 / 选2 / 第三个选项”，返回 0..2 索引，否则 None。"""
    m = _CHOICE_RE.match((text or "").strip())
    if not m:
        return None
    mp = {"1": 0, "一": 0, "2": 1, "二": 1, "3": 2, "三": 2}
    return mp.get(m.group(1))


def merge_utterances(parts: list[str]) -> str:
    """把 2 秒内连续识别出的多段短语合并成自然的一句话（纯本地规则，<0.1ms）。"""
    cleaned: list[str] = []
    for raw in parts:
        s = (raw or "").strip()
        if not s:
            continue
        # 去掉段尾句号/感叹号，保留疑问号以便判断是不是提问
        if s[-1] in "。！!.,，、":
            s = s[:-1].strip()
        if not s:
            continue
        if cleaned:
            prev = cleaned[-1]
            # 如果两段之间有 1-2 个重叠边界字（缓冲拼接常见），自动去重
            overlap = 0
            for k in (3, 2, 1):
                if len(prev) >= k and len(s) >= k and prev[-k:] == s[:k]:
                    overlap = k
                    break
            if overlap:
                s = s[overlap:].strip()
            if not s:
                continue
            # 英文单词之间补空格，中文直接拼接或用逗号连接长分句
            if prev[-1].isascii() and prev[-1].isalnum() and s[0].isascii() and s[0].isalnum():
                cleaned[-1] = f"{prev} {s}"
                continue
            if len(prev) >= 5 and len(s) >= 4 and not s.startswith(("并且", "然后", "再", "和", "跟", "把", "的", "了", "吗", "呢")):
                cleaned.append(s)
                continue
            cleaned[-1] = f"{prev}{s}"
            continue
        cleaned.append(s)
    return "，".join(cleaned)


def suggest_next(
    *,
    task: str = "",
    summary: str = "",
    app: str = "",
    title: str = "",
    elements: list[str] | None = None,
    web_url: str = "",
    confirmed: list[str] | None = None,
    model_next: list[str] | None = None,
) -> list[str]:
    """推理当前状态最可能的 3 个下一步意图选项（优先采纳模型顺带给出的建议，再用本地规则补齐至 3 个）。"""
    out: list[str] = []

    def add(item: str):
        s = (item or "").strip()
        if s and s not in out and len(out) < 3:
            out.append(s[:28])

    for m in model_next or ():
        add(m)

    t = (task + " " + summary).lower()
    app_l = (app or "").lower()
    title_l = (title or "").lower()
    cmds = " ; ".join(confirmed or ()).lower()
    els_text = " ".join(elements or ()).lower()

    # 1. 刚输入了文本/提示词，但还没提交发送
    typed = any(c.startswith(("type ", "el_type ", "web type ")) for c in (confirmed or ()))
    submitted = any(k in cmds for k in ("press enter", "submit", "发送", "搜索", "search", "send"))
    if typed and not submitted:
        if any(k in app_l + title_l for k in ("chatgpt", "codex", "claude", "yuanbao", "doubao", "kimi")):
            add("立即发送给 AI")
            add("帮我润色刚才的提示词")
            add("清空输入框重来")
        elif any(k in app_l + title_l for k in ("wechat", "weixin", "qq", "dingtalk", "feishu", "slack", "teams")):
            add("立即发送消息")
            add("再补充一句话")
            add("撤回清空刚才的字")
        else:
            add("按下回车提交")
            add("全选清空重输")
            add("帮我检查刚才写的内容")

    # 2. 按网页 / 应用场景推理
    if web_url or any(k in app_l for k in ("chrome", "msedge", "firefox")):
        if "search" in t or "搜索" in t or "查" in t:
            add("总结当前页面核心内容")
            add("打开第一个搜索结果")
            add("向下滚动查看更多")
        else:
            add("总结当前网页内容")
            add("网页后退上一页")
            add("向下滚动一屏")
    elif any(k in app_l + title_l for k in ("chatgpt", "codex")):
        add("读取当前 AI 回复内容")
        add("新建一个对话")
        add("继续追问一个问题")
    elif "notepad" in app_l or "记事本" in title_l:
        add("保存当前文件 (Ctrl+S)")
        add("继续往下续写一段")
        add("全选复制全部内容")
    elif "code" in app_l or "cursor" in app_l:
        add("运行或测试当前代码")
        add("解释屏幕上的报错信息")
        add("保存所有更改")
    elif "explorer" in app_l or "资源管理器" in title_l:
        add("按修改时间排序")
        add("新建一个文件夹")
        add("打开选中的项目")

    # 3. 结合界面上真实存在的高价值按钮（例如“发送”“保存”“运行”“下一步”）
    if len(out) < 3 and els_text:
        for kw, label in [("发送", "点击「发送」"), ("提交", "点击「提交」"), ("保存", "点击「保存」"),
                          ("运行", "点击「运行」"), ("下一步", "点击「下一步」"), ("下载", "点击「下载」")]:
            if kw in els_text:
                add(label)

    # 4. 通用高质量兜底，保证始终凑满 3 个实用选项
    for fallback in ("解释当前屏幕内容", "向下滚动查看更多", "切换到其他窗口"):
        add(fallback)
    return out[:3]
