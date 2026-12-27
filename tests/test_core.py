from freefall_win.agent.commands import ParseError, parse, quote, tokenize
from freefall_win.agent.instant import match, plan
from freefall_win.desktop.keys import parse_combo
from freefall_win.providers.llm import lines_from
from freefall_win.core.safety import SafetyGate
import pytest


def test_parse_basic():
    c = parse("click 100 200 right x2")
    assert c.verb == "click" and c.args == {"x": 100, "y": 200, "button": "right", "count": 2}
    assert parse("double 5 6").verb == "double"
    assert parse("drag 1 2 3 4").args["x2"] == 3
    assert parse("scroll 10 10 0 300").args["dy"] == 300
    assert parse("wait 99999").args["ms"] == 10000


def test_parse_text_and_escapes():
    c = parse('type "他说 \\"你好\\"\\n第二行"')
    assert c.args["text"] == '他说 "你好"\n第二行'
    assert parse("type “中文引号”").args["text"] == "中文引号"
    assert parse('say "好的"').args["text"] == "好的"
    assert parse(quote_line := "type " + quote('a"b\\c')).args["text"] == 'a"b\\c'


def test_parse_elements_and_keys():
    assert parse("press #12").verb == "el_press"
    c = parse('type #3 "hello"')
    assert c.verb == "el_type" and c.args == {"id": 3, "text": "hello"}
    assert parse("focus #2").args["id"] == 2
    assert parse("press cmd+shift+t").args["keys"] == ["ctrl", "shift", "t"]
    assert parse("press return").args["keys"] == ["enter"]
    assert parse('point #4 "这里"').verb == "el_point"


def test_parse_noise():
    assert parse("") is None
    assert parse("```") is None
    assert parse("1. click 3 4").verb == "click"
    assert parse("- press enter").verb == "press"
    with pytest.raises(ParseError):
        parse("fly 1 2")
    with pytest.raises(ParseError):
        parse("press hyper+q")


def test_combo():
    assert parse_combo("ctrl++") == ["ctrl", "="]
    assert parse_combo("win+d") == ["win", "d"]
    assert parse_combo("bogus") is None


def test_instant_zh_en():
    assert match("打开记事本").text == "记事本"
    assert match("open Notepad").text == "Notepad"
    assert match("打开设置并开启深色模式") is None
    assert match("向下滚动").dy > 0
    assert match("往上滚 5").dy == -5 * 120
    assert match("scroll down 2").dy == 240
    assert match("复制").keys == ("ctrl", "c")
    assert match("下一个标签").keys == ("ctrl", "tab")
    assert match("按 ctrl+t").keys == ("ctrl", "t")
    assert match("press enter").keys == ("enter",)
    assert match("输入 你好世界").text == "你好世界"
    assert match("type a reply to Anna") is None
    assert match("双击").count == 2
    assert match("右键").button == "right"
    assert match("帮我订一张去上海的机票") is None
    assert match("again") is None
    assert match("再来一次", last_scroll=(0.0, 0, 360), now=3.0).kind == "repeat"


def test_instant_plan():
    assert plan(match("scroll down"), 1000, 800, (10, 20)) == ["scroll 10 20 0 360"]
    assert plan(match("双击"), 1000, 800, (5, 6)) == ["double 5 6"]


def test_safety():
    g = SafetyGate("drive", True, "打开记事本写字")
    assert g.check(parse('type "rm -rf /"')).action == "deny"
    assert g.check(parse('type "Remove-Item C:\\\\ -Recurse"')).action == "deny"
    assert g.check(parse('type "format c:"')).action == "deny"
    assert g.check(parse('type "please format the report"')).action == "allow"
    assert g.check(parse("press shift+delete")).action == "confirm"
    assert g.check(parse("click 1 2"), target_name="发送").action == "confirm"
    assert g.check(parse("click 1 2"), target_name="Send").action == "confirm"
    assert g.check(parse("click 1 2"), target_name="Codex 构建、调试和发布").action == "allow"
    assert g.check(parse("click 1 2"), target_name="搜索").action == "allow"
    assert g.check(parse('type "pw"'), focus_password=True).action == "confirm"
    assert g.check(parse('type "a\\nb"'), focus_role="document").action == "allow"
    assert g.check(parse('type "a\\nb"'), focus_role="edit").action == "confirm"
    g2 = SafetyGate("drive", True, "给张三发消息说晚上好")
    assert g2.check(parse("press enter"), focus_role="edit").action == "confirm"
    assert SafetyGate("drive", False).check(parse("press shift+delete")).action == "allow"
    assert SafetyGate("guide").check(parse("click 1 2")).action == "deny"
    assert SafetyGate("guide").check(parse("point 1 2")).action == "allow"
    # 允许完全访问：跳过确认与危险拦截，但引导模式依然不操作电脑
    fa = SafetyGate("drive", True, "清理", full_access=True)
    assert fa.check(parse('type "rm -rf /"')).action == "allow"
    assert fa.check(parse("press shift+delete")).action == "allow"
    assert SafetyGate("guide", True, "", full_access=True).check(parse("click 1 2")).action == "deny"


def test_lines_from_stream():
    chunks = ["cli", "ck 1 2\npre", "ss ent", "er\n", "done \"ok\""]
    assert list(lines_from(iter(chunks))) == ["click 1 2", "press enter", 'done "ok"']


def test_resolve_open_local_before_web(monkeypatch):
    from freefall_win.desktop import executor
    fake_apps = [
        ("chatgpt", "Chrome._crx_afghpkfhdbmnkimbbfokcefleb"),
        ("ChatGPT", "OpenAI.Codex_2p2nqsd0c76g0!App"),
        ("Codex 一键安装器", "cn.feelo.top.codex-setup"),
        ("百度网盘", "C:\\BaiduNetdisk\\BaiduNetdisk.exe"),
    ]
    monkeypatch.setattr(executor, "start_apps", lambda refresh=False: fake_apps)
    assert executor.resolve_open("ChatGPT") == ("app", "OpenAI.Codex_2p2nqsd0c76g0!App")
    assert executor.resolve_open("Codex") == ("app", "OpenAI.Codex_2p2nqsd0c76g0!App")
    assert executor.resolve_open("本地的 Codex") == ("app", "OpenAI.Codex_2p2nqsd0c76g0!App")
    assert executor.resolve_open("ChatGPT 网页版") == ("url", "https://chatgpt.com")
    assert executor.resolve_open("百度") == ("url", "https://www.baidu.com")
    assert executor.resolve_open("百度网盘") == ("app", "C:\\BaiduNetdisk\\BaiduNetdisk.exe")
