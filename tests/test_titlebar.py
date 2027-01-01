import ctypes
import re
import sys
from ctypes import wintypes as w
from types import SimpleNamespace

import pytest

from photovault.web import server, titlebar
from tests.test_web import site  # noqa: F401

BUTTONS = (292, 57)  # at 200 %


@pytest.mark.parametrize("x, y, zoomed, what", [
    (1987 - 20, 30, False, titlebar.CLOSE), (1987 - 146, 30, False, titlebar.MAXIMIZE), (1987 - 280, 30, False, titlebar.MINIMIZE),
    (1987 - 20, 65, True, titlebar.CLOSE), (1987 - 20, 65, False, titlebar.CAPTION), (1987 - 300, 30, False, titlebar.CAPTION),
    (900, 3, False, titlebar.TOP), (5, 3, False, titlebar.TOPLEFT), (1995, 3, False, titlebar.TOPRIGHT), (900, 3, True, titlebar.CAPTION)])
def test_places_in_the_bar(x, y, zoomed, what):
    assert titlebar.hit(x, y, 2000, BUTTONS, 13, 8, zoomed) == what


def test_colour_is_the_one_in_the_style():
    css = open(server.STATIC + "/topbar.css", encoding="utf-8").read()
    js = open(server.STATIC + "/topbar.js", encoding="utf-8").read()
    assert titlebar.colorref("#1a200f") == 0x0F201A
    assert titlebar.COLOR in css and titlebar.COLOR in js and f"--bar: {titlebar.HEIGHT}px" in css


def test_page_knows_about_its_window(site):  # noqa: F811
    ask, app, *_ = site
    plain = ask("/index.html")[1]
    assert b'class="window"' not in plain
    app.bar = (292, 57)
    own = ask("/index.html")[1]
    assert re.search(rb'<html class="window" data-buttons="292 57" lang="en">', own)
    assert own.replace(b'class="window" data-buttons="292 57" ', b"") == plain


def test_colour_of_the_buttons(site):  # noqa: F811
    ask, app, *_ = site
    assert ask("/api/bar_color", "POST", {"color": "#0b0e05"})[0].status == 200  # a browser: nothing to paint
    got = []
    app.paint = got.append
    assert ask("/api/bar_color", "POST", {"color": "#0b0e05"})[0].status == 200 and got == ["#0b0e05"]
    for bad in ("red", "#fff", None, "#0b0e05;"):
        assert ask("/api/bar_color", "POST", {"color": bad})[0].status == 400
    assert got == ["#0b0e05"]


@pytest.fixture
def window():
    """A window nobody sees, with a child that stands for the page."""
    if sys.platform != "win32":
        pytest.skip("Windows only")
    u = ctypes.WinDLL("user32")
    u.CreateWindowExW.restype = w.HWND
    u.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD] + [ctypes.c_int] * 4 + [w.HWND, w.HMENU, w.HINSTANCE, ctypes.c_void_p]
    u.DestroyWindow.argtypes = u.IsWindow.argtypes = [w.HWND]
    u.SetWindowPos.argtypes = [w.HWND, w.HWND] + [ctypes.c_int] * 4 + [w.UINT]
    u.GetClientRect.argtypes = [w.HWND, ctypes.c_void_p]
    u.GetWindowRgnBox.argtypes = [w.HWND, ctypes.c_void_p]
    top = u.CreateWindowExW(0, "STATIC", "Test", 0x00CF0000, 50, 50, 900, 500, None, None, None, None)
    page = u.CreateWindowExW(0, "STATIC", "", 0x40000000, 0, 0, 900, 500, top, None, None, None)

    def height():
        r = w.RECT()
        u.GetClientRect(top, ctypes.byref(r))
        return r.bottom
    yield SimpleNamespace(u=u, top=top, page=page, height=height)
    if u.IsWindow(top):
        u.DestroyWindow(top)


def own(window, *a):
    try:
        return titlebar.TitleBar(window.top, window.page, *a)
    except OSError as e:
        pytest.skip(str(e))  # before Windows 11


def test_page_gets_the_height_of_the_title_bar_and_gives_it_back(window):
    before, told = window.height(), []
    bar = own(window, told.append)
    after = window.height()
    assert after > before + 15 and len(told) == 1 and told[0][0] > told[0][1] > 0
    assert window.u.GetWindowRgnBox(window.page, ctypes.byref(w.RECT())) == 3  # not a plain rectangle: the buttons are cut out
    window.u.SetWindowPos(window.top, None, 0, 0, 700, 400, 0x16)
    assert window.height() == after - 100 and len(told) == 1  # the buttons are as large as before, so nothing to tell
    bar.detach()
    assert window.height() == before - 100 and window.u.GetWindowRgnBox(window.page, ctypes.byref(w.RECT())) == 0


def test_window_closes_without_trouble(window):
    bar = own(window)
    window.u.DestroyWindow(window.top)
    assert not window.u.IsWindow(window.top) and not bar.on


def test_normal_title_bar_stays_if_anything_fails(window, monkeypatch):
    own(window).detach()
    before = window.height()
    monkeypatch.setattr(titlebar.TitleBar, "cut", lambda self: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        titlebar.TitleBar(window.top, window.page)
    assert window.height() == before
