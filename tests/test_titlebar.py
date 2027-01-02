import ctypes
import sys
from ctypes import wintypes as w
from types import SimpleNamespace

import pytest

from photovault.web import server, titlebar
from tests.test_web import site  # noqa: F401


@pytest.mark.parametrize("x, y, strip, what", [
    (1999, 60, 8, titlebar.CLOSE), (1999, 0, 0, titlebar.CLOSE), (2000 - 132, 87, 8, titlebar.MAXIMIZE), (2000 - 264, 30, 8, titlebar.MINIMIZE),
    (900, 3, 8, titlebar.TOP), (5, 3, 8, titlebar.TOPLEFT), (1995, 3, 8, titlebar.TOPRIGHT), (1995, 3, 0, titlebar.CLOSE)])
def test_places_in_the_bar(x, y, strip, what):
    assert titlebar.hit(x, y, 2000, 264, strip) == what


def test_sizes_are_the_ones_in_the_style():
    css = open(server.STATIC + "/topbar.css", encoding="utf-8").read()
    assert f"--bar: {titlebar.HEIGHT}px" in css and f":root.window {{ --buttons: {titlebar.BUTTONS}px; }}" in css
    for name in titlebar.NAMES.values():
        assert f"#win.over-{name} .{name}" in css


def test_page_knows_about_its_window(site):  # noqa: F811
    ask, app, *_ = site
    plain = ask("/index.html")[1]
    assert b'class="window"' not in plain  # a browser: no buttons
    app.bar = True
    own = ask("/index.html")[1]
    assert b'<html class="window" lang="en">' in own and own.replace(b'class="window" ', b"", 1) == plain


def test_page_tells_the_size_of_its_buttons(site):  # noqa: F811
    ask, app, *_ = site
    assert ask("/api/bar_size", "POST", {"width": 264, "height": 88})[0].status == 200  # a browser: nobody to tell
    got = []
    app.place = got.append
    assert ask("/api/bar_size", "POST", {"width": 264, "height": 88})[0].status == 200 and got == [(264, 88)]
    for bad in (0, -5, 1.5, "264", None, True, 99999):
        assert ask("/api/bar_size", "POST", {"width": bad, "height": 88})[0].status == 400
    assert got == [(264, 88)]


@pytest.fixture
def window():
    """A window nobody sees."""
    if sys.platform != "win32":
        pytest.skip("Windows only")
    u = ctypes.WinDLL("user32")
    u.CreateWindowExW.restype = w.HWND
    u.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD] + [ctypes.c_int] * 4 + [w.HWND, w.HMENU, w.HINSTANCE, ctypes.c_void_p]
    u.DestroyWindow.argtypes = u.IsWindow.argtypes = [w.HWND]
    u.SetWindowPos.argtypes = [w.HWND, w.HWND] + [ctypes.c_int] * 4 + [w.UINT]
    u.GetClientRect.argtypes = [w.HWND, ctypes.c_void_p]
    top = u.CreateWindowExW(0, "STATIC", "Test", 0x00CF0000, 50, 50, 900, 500, None, None, None, None)

    def height():
        r = w.RECT()
        u.GetClientRect(top, ctypes.byref(r))
        return r.bottom
    yield SimpleNamespace(u=u, top=top, height=height)
    if u.IsWindow(top):
        u.DestroyWindow(top)


def own(window, *a):
    return titlebar.TitleBar(window.top, *a)


def test_page_gets_the_height_of_the_title_bar_and_gives_it_back(window):
    before = window.height()
    bar = own(window)
    after = window.height()
    assert after > before + 15 and window.u.IsWindow(bar.pane)
    window.u.SetWindowPos(window.top, None, 0, 0, 700, 400, 0x16)
    assert window.height() == after - 100
    bar.detach()
    assert window.height() == before - 100 and bar.pane is None


def test_pane_lies_over_the_buttons_and_the_top_edge_only(window):
    bar = own(window)
    c, r = w.RECT(), w.RECT()
    for size in (None, (300, 100)):  # as in the style, then as the page tells it
        bar.place(size)
        bw, bh = bar.buttons()
        window.u.GetClientRect(window.top, ctypes.byref(c))
        window.u.GetClientRect(bar.pane, ctypes.byref(r))
        assert (r.right, r.bottom) == (c.right, bh) and size in (None, (bw, bh))
        region = bar.gdi.CreateRectRgn(0, 0, 0, 0)
        bar.user.GetWindowRgn(w.HWND(bar.pane), w.HRGN(region))
        inside = [bool(bar.gdi.PtInRegion(w.HRGN(region), x, y)) for x, y in ((c.right - 1, bh - 1), (c.right - bw, bh - 1), (c.right - bw - 1, bh - 1), (5, 0), (5, bh // 2))]
        bar.gdi.DeleteObject(region)
        assert inside == [True, True, False, True, False]


def test_mouse_on_the_buttons(window, monkeypatch):
    told, pressed, passed = [], [], []
    bar = own(window, told.append)
    monkeypatch.setattr(bar, "press", pressed.append)
    monkeypatch.setattr(bar.user, "TrackMouseEvent", lambda _: 1)  # the real mouse is somewhere else
    say = bar.user.SendMessageW
    say(bar.pane, titlebar.MOVE, titlebar.CLOSE, 0)
    say(bar.pane, titlebar.MOVE, titlebar.MAXIMIZE, 0)
    say(bar.pane, titlebar.DOWN, titlebar.MAXIMIZE, 0)
    say(bar.pane, titlebar.UP, titlebar.MAXIMIZE, 0)
    assert told == ["over-close", "over-max", "over-max down", ""] and pressed == [titlebar.MAXIMIZE]
    say(bar.pane, titlebar.DOWN, titlebar.CLOSE, 0)
    say(bar.pane, titlebar.LEAVE, 0, 0)  # pulled away while held: nothing happens
    say(bar.pane, titlebar.UP, titlebar.CLOSE, 0)
    assert told[-1] == "" and pressed == [titlebar.MAXIMIZE]
    say(window.top, titlebar.NCACTIVATE, 0, 0)
    assert told[-1] == "away"
    say(window.top, titlebar.NCACTIVATE, 1, 0)
    assert told[-1] == ""
    monkeypatch.setattr(bar.user, "SendMessageW", lambda *a: passed.append(a) or 0)
    say(bar.pane, titlebar.DOWN, titlebar.TOP, 7)  # the top edge: the window does it
    assert passed == [(window.top, titlebar.DOWN, titlebar.TOP, 7)]


def test_window_closes_without_trouble(window):
    bar = own(window)
    window.u.DestroyWindow(window.top)
    assert not window.u.IsWindow(window.top) and not bar.on and bar.pane is None


def test_normal_title_bar_stays_if_anything_fails(window, monkeypatch):
    before = window.height()
    monkeypatch.setattr(titlebar.TitleBar, "place", lambda self: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        own(window)
    assert window.height() == before
