"""The bar at the top of the page is the title bar of the window. Windows still draws and handles its own three buttons, and moves, snaps
and resizes the window as always. If anything here fails, the normal title bar of Windows stays."""
import ctypes
import logging
import sys
from ctypes import wintypes as w

HEIGHT, EDGE = 44, 4  # the bar, like --bar in topbar.css, and the strip above it where the mouse changes the height of the window
COLOR = "#1a200f"  # behind the buttons, like the right end of #bar in topbar.css
NCDESTROY, NCCALCSIZE, NCHITTEST, SIZE, MOVED, DPICHANGED = 0x82, 0x83, 0x84, 5, 0x232, 0x2E0
CAPTION, MINIMIZE, MAXIMIZE, TOP, TOPLEFT, TOPRIGHT, CLOSE = 2, 8, 9, 12, 13, 14, 20
LRESULT = ctypes.c_ssize_t
log = logging.getLogger(__name__)


class Margins(ctypes.Structure):
    _fields_ = [(n, ctypes.c_int) for n in ("left", "right", "top", "bottom")]


def _libs():
    global PROC
    PROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM, ctypes.c_size_t, ctypes.c_size_t)
    u, c, g, d = (ctypes.WinDLL(n) for n in ("user32", "comctl32", "gdi32", "dwmapi"))  # own copies: pywebview sets other types
    n, p = ctypes.c_int, ctypes.c_void_p
    for f, res, args in (
            (c.SetWindowSubclass, w.BOOL, [w.HWND, PROC, ctypes.c_size_t, ctypes.c_size_t]), (c.RemoveWindowSubclass, w.BOOL, [w.HWND, PROC, ctypes.c_size_t]),
            (c.DefSubclassProc, LRESULT, [w.HWND, w.UINT, w.WPARAM, w.LPARAM]), (u.GetDpiForWindow, w.UINT, [w.HWND]), (u.SetThreadDpiAwarenessContext, p, [p]), (u.IsZoomed, w.BOOL, [w.HWND]),
            (u.GetSystemMetricsForDpi, n, [n, w.UINT]), (u.GetWindowRect, w.BOOL, [w.HWND, p]), (u.GetClientRect, w.BOOL, [w.HWND, p]),
            (u.SetWindowPos, w.BOOL, [w.HWND, w.HWND, n, n, n, n, w.UINT]), (u.SetWindowRgn, n, [w.HWND, w.HRGN, w.BOOL]),
            (g.CreateRectRgn, w.HRGN, [n] * 4), (g.CombineRgn, n, [w.HRGN, w.HRGN, w.HRGN, n]), (g.DeleteObject, w.BOOL, [p]),
            (d.DwmDefWindowProc, w.BOOL, [w.HWND, w.UINT, w.WPARAM, w.LPARAM, p]), (d.DwmExtendFrameIntoClientArea, ctypes.c_long, [w.HWND, p]),
            (d.DwmGetWindowAttribute, ctypes.c_long, [w.HWND, w.DWORD, p, w.DWORD]), (d.DwmSetWindowAttribute, ctypes.c_long, [w.HWND, w.DWORD, p, w.DWORD])):
        f.restype, f.argtypes = res, args
    return u, c, g, d


def hit(x, y, width, buttons, edge, strip, zoomed):
    """What is at this place of the window, in pixels from its left top corner. edge: the invisible border at the sides."""
    if not zoomed and y < strip:
        return TOPLEFT if x < edge + 2 * strip else TOPRIGHT if x >= width - edge - 2 * strip else TOP
    bw, bh = buttons
    k = width - edge - x  # from the right
    if 0 <= k < bw and y < bh + (edge if zoomed else 0):
        return (CLOSE, MAXIMIZE, MINIMIZE)[min(2, int(k * 3 / bw))]
    return CAPTION


def colorref(color: str) -> int:
    r, g, b = bytes.fromhex(color.removeprefix("#"))
    return r | g << 8 | b << 16


class TitleBar:
    def __init__(self, hwnd: int, page: int, changed=lambda size: None):
        """hwnd: the window, page: the control in it that shows the page. Everything here runs on the thread of the window.
        changed: gets the width and height of the three buttons in real pixels, whenever they change."""
        self.hwnd, self.page, self.changed, self.color, self.size, self.on = hwnd, page, changed, COLOR, None, False
        self.user, self.ctl, self.gdi, self.dwm = _libs()
        self.proc = PROC(self._proc)  # has to live as long as the window
        if not self.paint():
            raise OSError("this Windows does not colour its title bar")
        try:
            if not self.ctl.SetWindowSubclass(hwnd, self.proc, 1, 0):
                raise OSError("not the thread of the window")
            self.on = True
            self._frame()
            self.cut()
        except Exception:
            self.detach()
            raise

    def _px(self, n):
        return round(n * self.user.GetDpiForWindow(self.hwnd) / 96)

    def _edge(self):  # the invisible border where the mouse changes the size
        dpi = self.user.GetDpiForWindow(self.hwnd)
        return self.user.GetSystemMetricsForDpi(33, dpi) + self.user.GetSystemMetricsForDpi(92, dpi)

    def _frame(self, height=HEIGHT):
        if self.dwm.DwmExtendFrameIntoClientArea(self.hwnd, ctypes.byref(Margins(0, 0, self._px(height), 0))):
            raise OSError("no window frame")
        self.user.SetWindowPos(self.hwnd, None, 0, 0, 0, 0, 0x37)  # measure the frame again

    def paint(self, color: str | None = None) -> bool:
        """The colour behind the buttons, which are always light."""
        self.color = color or self.color
        return not any([self.dwm.DwmSetWindowAttribute(self.hwnd, key, ctypes.byref(ctypes.c_int(v)), 4) for key, v in ((20, 1), (35, colorref(self.color)))])

    def detach(self):
        """Back to the title bar of Windows."""
        if self.on:
            self.on = False
            self.ctl.RemoveWindowSubclass(self.hwnd, self.proc, 1)
        self.user.SetWindowRgn(self.page, None, True)
        self._frame(0)

    def buttons(self) -> tuple[int, int]:
        """Width and height of the three buttons of Windows, from the right top corner of the page."""
        r = w.RECT()
        if self.dwm.DwmGetWindowAttribute(self.hwnd, 5, ctypes.byref(r), ctypes.sizeof(r)) or r.right <= r.left:
            return self._px(146), self._px(30)
        k = self._scale()
        return round((r.right - r.left) * k), round(r.bottom * k) - (self._edge() if self.user.IsZoomed(self.hwnd) else 0)

    def _scale(self):
        """On a monitor with another scaling Windows enlarges the picture of the window, and only the buttons are told in pixels of that monitor."""
        mine, real = w.RECT(), w.RECT()
        self.user.GetWindowRect(self.hwnd, ctypes.byref(mine))
        was = self.user.SetThreadDpiAwarenessContext(-4)  # for one question: the real pixels
        try:
            self.user.GetWindowRect(self.hwnd, ctypes.byref(real))
        finally:
            self.user.SetThreadDpiAwarenessContext(was)
        return (mine.right - mine.left) / ((real.right - real.left) or 1) if was else 1

    def cut(self):
        """The page leaves the place of the buttons free, and a strip at the top that changes the height."""
        c = w.RECT()
        self.user.GetClientRect(self.hwnd, ctypes.byref(c))
        if not c.right:
            return  # minimized
        size = bw, bh = self.buttons()
        strip = 0 if self.user.IsZoomed(self.hwnd) else self._px(EDGE)
        a, b = self.gdi.CreateRectRgn(0, strip, c.right, c.bottom), self.gdi.CreateRectRgn(c.right - bw, 0, c.right, bh)
        self.gdi.CombineRgn(a, a, b, 4)
        self.gdi.DeleteObject(b)
        if not self.user.SetWindowRgn(self.page, a, True):
            self.gdi.DeleteObject(a)  # otherwise it belongs to Windows from here
        if size != self.size:
            self.size = size
            self.changed(size)

    def _hit(self, lp):
        r = w.RECT()
        self.user.GetWindowRect(self.hwnd, ctypes.byref(r))
        x, y = ctypes.c_short(lp & 0xFFFF).value - r.left, ctypes.c_short((lp >> 16) & 0xFFFF).value - r.top  # both can be negative on a second monitor
        return hit(x, y, r.right - r.left, self.buttons(), self._edge(), self._px(EDGE), self.user.IsZoomed(self.hwnd))

    def _proc(self, h, m, wp, lp, _id, _data):
        try:
            out = LRESULT(0)
            if m != NCCALCSIZE and self.dwm.DwmDefWindowProc(h, m, wp, lp, ctypes.byref(out)):
                return out.value  # the buttons: hover, press, and the choice of places on the screen
            top = ctypes.cast(lp, ctypes.POINTER(w.RECT))[0].top if m == NCCALCSIZE and wp else None
        except Exception:
            log.exception("title bar")
            top = None
        res = self.ctl.DefSubclassProc(h, m, wp, lp)
        try:
            if top is not None:  # the page starts where the title bar of Windows would be
                ctypes.cast(lp, ctypes.POINTER(w.RECT))[0].top = top + (self._edge() if self.user.IsZoomed(h) else 0)
            elif m == NCHITTEST and res == 1:
                return self._hit(lp)
            elif m == DPICHANGED:
                self._frame()
                self.cut()
            elif m in (SIZE, MOVED):  # moved: maybe to another monitor
                self.cut()
            elif m == NCDESTROY:
                self.on = False
                self.ctl.RemoveWindowSubclass(h, self.proc, 1)
        except Exception:
            log.exception("title bar")
        return res


def attach(window, app):
    """Give a pywebview window its own title bar. app.bar tells the page about it: the size of the buttons, or None."""
    def before_show():  # runs on the thread of the window, before anything is visible
        from System import Action
        from System.Drawing import Color
        form = window.native
        view, was = form.browser.webview, form.BackColor

        def changed(size):
            app.bar = size
            form.BeginInvoke(Action(lambda: tell(size)))  # not in the middle of a message of Windows

        def tell(size):
            if view.CoreWebView2 is not None:
                view.CoreWebView2.ExecuteScriptAsync("window.ownBar?.(%d, %d)" % size)

        def ready(_sender, _args):
            try:
                view.CoreWebView2.Settings.IsNonClientRegionSupportEnabled = True  # app-region in topbar.css
            except Exception:  # WebView2 is too old: without this nobody could move the window
                log.warning("no title bar of its own", exc_info=True)
                give_up()

        def give_up():
            app.bar = app.paint = None
            form.BackColor = was
            bar.detach()
            form.BeginInvoke(Action(lambda: tell((0, 0))))
            window.events.loaded += lambda: form.BeginInvoke(Action(lambda: tell((0, 0))))  # the page may have asked before

        try:
            bar = TitleBar(form.Handle.ToInt64(), view.Handle.ToInt64(), changed)
        except Exception:
            app.bar = None
            return log.warning("no title bar of its own", exc_info=True)
        form.titlebar = bar
        form.BackColor = Color.Black  # Windows draws its frame where the window is black
        form.update_title_bar_theme = bar.paint  # pywebview would make the buttons dark when Windows changes to light
        app.paint = lambda color: form.BeginInvoke(Action(lambda: bar.paint(color))) and None
        view.CoreWebView2InitializationCompleted += ready

    if sys.platform == "win32":
        window.events.before_show += before_show
