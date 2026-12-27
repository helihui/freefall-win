"""自动更新检查（查询 GitHub Releases 最新版本，非阻塞安全超时）。"""
from __future__ import annotations

import httpx

from .. import __version__

RELEASE_API = "https://api.github.com/repos/helihui/freefall-win/releases/latest"


def _parse_ver(v: str) -> tuple[int, ...]:
    nums = []
    for p in (v or "").lstrip("vV").split("."):
        digits = "".join(c for c in p if c.isdigit())
        nums.append(int(digits) if digits else 0)
    return tuple(nums)


def check_for_updates(timeout: float = 3.0) -> dict | None:
    """若有更新版本返回 {'current', 'latest', 'url'}，否则返回 None。"""
    try:
        r = httpx.get(RELEASE_API, timeout=timeout, headers={"Accept": "application/vnd.github+json"})
        if r.status_code != 200:
            return None
        data = r.json()
        tag = str(data.get("tag_name") or "")
        if tag and _parse_ver(tag) > _parse_ver(__version__):
            return {"current": __version__, "latest": tag, "url": str(data.get("html_url") or "")}
    except Exception:
        pass
    return None
