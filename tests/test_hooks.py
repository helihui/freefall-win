from freefall_win.hooks import Hooks

CTRL, LWIN, SHIFT, SPACE, ESC, A = 0xA2, 0x5B, 0xA0, 0x20, 0x1B, 0x41


def make():
    ev = []
    h = Hooks("ctrl+win", "ctrl+shift+space",
              on_ptt_down=lambda: ev.append("down"), on_ptt_up=lambda: ev.append("up"),
              on_bar=lambda: ev.append("bar"), on_kill=lambda: ev.append("kill"),
              on_user_input=lambda: ev.append("input"), on_escape=lambda: ev.append("esc"))
    return h, ev


def test_ptt_ctrl_then_win_swallows_win():
    h, ev = make()
    assert h._key(CTRL, True) is False
    assert h._key(LWIN, True) is True      # 吞掉 Win，避免开始菜单
    assert ev == ["down"]
    assert h._key(LWIN, False) is True
    assert ev == ["down", "up"]
    assert h._key(CTRL, False) is False


def test_ptt_win_then_ctrl():
    h, ev = make()
    assert h._key(LWIN, True) is False
    h._key(CTRL, True)
    assert ev == ["down"]
    h._key(CTRL, False)
    assert ev == ["down", "up"]


def test_bar_hotkey_and_kill_and_input():
    h, ev = make()
    h._key(CTRL, True)
    h._key(SHIFT, True)
    assert h._key(SPACE, True) is True
    assert h._key(SPACE, False) is True
    h._key(SHIFT, False)
    h._key(CTRL, False)
    assert ev == ["bar"]
    h._key(ESC, True); h._key(ESC, False)
    h._key(ESC, True); h._key(ESC, False)
    assert ev[-2:] == ["esc", "kill"]
    h._key(A, True)
    assert ev[-1] == "input"
