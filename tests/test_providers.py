"""提供方协议测试：用 httpx.MockTransport 模拟三种 API 的 SSE 流，验证解析、可选参数自动降级。"""
import json
import threading

import httpx

from freefall_win.providers import llm as providers
from freefall_win.core.config import Settings
from freefall_win.providers.llm import Msg, lines_from, make_provider


def _install(base: str, handler):
    host = base.split("/", 3)
    key = "/".join(host[:3])
    providers._clients[key] = httpx.Client(transport=httpx.MockTransport(handler))


def _sse(events: list) -> bytes:
    return "".join(f"data: {json.dumps(e)}\n\n" for e in events).encode() + b"data: [DONE]\n\n"


def test_openai_chat_stream_and_param_drop(monkeypatch):
    monkeypatch.setattr(providers, "get_key", lambda p: "sk-test")
    seen = []

    def handler(req: httpx.Request):
        body = json.loads(req.content)
        seen.append(body)
        if "reasoning_effort" in body:
            return httpx.Response(400, json={"error": {"message": "Unsupported parameter: 'reasoning_effort'"}})
        assert body["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
        chunks = ["click 10", " 20\npress en", "ter\ndone \"好\"\n"]
        return httpx.Response(200, content=_sse([{"choices": [{"delta": {"content": c}}]} for c in chunks]))

    s = Settings(provider="openai")
    _install(s.effective_base_url(), handler)
    p = make_provider(s)
    out = list(lines_from(p.stream("sys", [Msg("user", "hi", [b"\xff\xd8jpg"])], threading.Event())))
    assert out == ["click 10 20", "press enter", 'done "好"']
    assert len(seen) == 2 and "reasoning_effort" in p.dropped


def test_muse_uses_openai_compatible(monkeypatch):
    monkeypatch.setattr(providers, "get_key", lambda p: "k")

    def handler(req):
        assert str(req.url) == "https://api.meta.ai/v1/chat/completions"
        assert json.loads(req.content)["model"] == "muse-spark-1.3"
        return httpx.Response(200, content=_sse([{"choices": [{"delta": {"content": "done \"ok\""}}]}]))

    s = Settings(provider="muse")
    _install(s.effective_base_url(), handler)
    assert "".join(make_provider(s).stream("s", [Msg("user", "x")], threading.Event())) == 'done "ok"'


def test_anthropic_stream(monkeypatch):
    monkeypatch.setattr(providers, "get_key", lambda p: "k")

    def handler(req):
        assert req.headers["x-api-key"] == "k"
        evs = [{"type": "message_start"},
               {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "say \"嗨\"\n"}},
               {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "done \"x\""}}]
        return httpx.Response(200, content=_sse(evs))

    s = Settings(provider="anthropic")
    _install(s.effective_base_url(), handler)
    out = list(lines_from(make_provider(s).stream("s", [Msg("user", "x", [b"j"])], threading.Event())))
    assert out == ['say "嗨"', 'done "x"']


def test_gemini_stream_and_space(monkeypatch):
    monkeypatch.setattr(providers, "get_key", lambda p: "k")

    def handler(req):
        assert ":streamGenerateContent" in str(req.url)
        body = json.loads(req.content)
        assert body["contents"][0]["parts"][0]["inline_data"]["mime_type"] == "image/jpeg"
        evs = [{"candidates": [{"content": {"parts": [{"text": "thinking", "thought": True}, {"text": "click 500 500\n"}]}}]}]
        return httpx.Response(200, content=_sse(evs))

    s = Settings(provider="gemini")
    assert s.effective_space() == "norm1000"
    _install(s.effective_base_url(), handler)
    out = list(lines_from(make_provider(s).stream("s", [Msg("user", "x", [b"j"])], threading.Event())))
    assert out == ["click 500 500"]


def test_error_scrubs_key(monkeypatch):
    monkeypatch.setattr(providers, "get_key", lambda p: "sk-secretsecretsecret")

    def handler(req):
        return httpx.Response(401, text="bad key sk-secretsecretsecret")

    s = Settings(provider="openrouter")
    _install(s.effective_base_url(), handler)
    try:
        list(make_provider(s).stream("s", [Msg("user", "x")], threading.Event()))
        assert False
    except providers.ProviderError as e:
        assert "secretsecret" not in str(e)
