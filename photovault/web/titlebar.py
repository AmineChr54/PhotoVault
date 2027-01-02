"""The bar at the top of the page is the title bar of the window. The page draws it, also the three buttons at its right end. A clear pane
over these buttons and over the top edge tells Windows what is there, so it moves, snaps and resizes the window as always and offers its
layouts at the maximise button (the page cannot say this itself: WebView2 159 only knows app-region: drag). If anything here fails, the
normal title bar of Windows stays."""
import ctypes
import json
import logging
import sys
from ctypes import wintypes as w

HEIGHT, BUTTONS, EDGE = 44, 132, 4  # --bar and --buttons in topbar.css, and the strip at the top where the mouse changes the height of the window
NCDESTROY, NCCALCSIZE, NCHITTEST, NCACTIVATE, SIZE, SYSCOMMAND, DPICHANGED = 0x82, 0x83, 0x84, 0x86, 5, 0x112, 0x2E0
MOVE, DOWN, UP, DOUBLE, RIGHT_DOWN, RIGHT_UP, LEAVE = 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x2A2  # the mouse on the pane
MINIMIZE, MAXIMIZE, TOP, TOPLEFT, TOPRIGHT, CLOSE = 8, 9, 12, 13, 14, 20
NAMES = {MINIMIZE: "min", MAXIMIZE: "max", CLOSE: "close"}
LRESULT = ctypes.c_ssize_t
log = logging.getLogger(__name__)


class Track(ctypes.Structure):
    _fields_ = [("size", w.DWORD), ("flags", w.DWORD), ("hwnd", w.HWND), ("time", w.DWORD)]


def _libs():
    global PROC
    PROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM, ctypes.c_size_t, ctypes.c_size_t)
    u, c, g, d = (ctypes.WinDLL(n) for n in ("user32", "comctl32", "gdi32", "dwmapi"))  # own copies: pywebview sets other types
    n, p = ctypes.c_int, ctypes.c_void_p
    for f, res, args in (
            (c.SetWindowSubclass, w.BOOL, [w.HWND, PROC, ctypes.c_size_t, ctypes.c_size_t]), (c.RemoveWindowSubclass, w.BOOL, [w.HWND, PROC, ctypes.c_size_t]),
            (c.DefSubclassProc, LRESULT, [w.HWND, w.UINT, w.WPARAM, w.LPARAM]), (u.GetDpiForWindow, w.UINT, [w.HWND]), (u.IsZoomed, w.BOOL, [w.HWND]),
            (u.GetSystemMetricsForDpi, n, [n, w.UINT]), (u.GetWindowRect, w.BOOL, [w.HWND, p]), (u.GetClientRect, w.BOOL, [w.HWND, p]),
            (u.SetWindowPos, w.BOOL, [w.HWND, w.HWND, n, n, n, n, w.UINT]), (u.SetWindowRgn, n, [w.HWND, w.HRGN, w.BOOL]),
            (u.CreateWindowExW, w.HWND, [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, n, n, n, n, w.HWND, w.HMENU, w.HINSTANCE, p]), (u.DestroyWindow, w.BOOL, [w.HWND]),
            (u.SetLayeredWindowAttributes, w.BOOL, [w.HWND, w.DWORD, w.BYTE, w.DWORD]), (u.TrackMouseEvent, w.BOOL, [p]),
            (u.PostMessageW, w.BOOL, [w.HWND, w.UINT, w.WPARAM, w.LPARAM]), (u.SendMessageW, LRESULT, [w.HWND, w.UINT, w.WPARAM, w.LPARAM]),
            (g.CreateRectRgn, w.HRGN, [n] * 4), (g.CombineRgn, n, [w.HRGN, w.HRGN, w.HRGN, n]), (g.DeleteObject, w.BOOL, [p]),
            (d.DwmSetWindowAttribute, ctypes.c_long, [w.HWND, w.DWORD, p, w.DWORD])):
        f.restype, f.argtypes = res, args
    return u, c, g, d


def hit(x, y, width, buttons, strip):
    """What is at this place of the pane, in pixels from its left top corner. strip: height of the top edge, 0 if the window is maximised."""
    if y < strip:
        return TOPLEFT if x < 3 * strip else TOPRIGHT if x >= width - 3 * strip else TOP
    return (CLOSE, MAXIMIZE, MINIMIZE)[max(0, min(2, (width - 1 - x) * 3 // buttons))]


class TitleBar:
    def __init__(self, hwnd: int, changed=lambda look: None):
        """Everything here runs on the thread of the window. changed: gets look() whenever the buttons look different."""
        self.hwnd, self.changed, self.on, self.pane = hwnd, changed, False, None
        self.size = None  # of the three buttons in real pixels, if the page told it
        self.over = self.down = None  # the button under the mouse, and the one it holds
        self.active, self.told = True, ""
        self.user, self.ctl, self.gdi, self.dwm = _libs()
        self.procs = PROC(self._proc), PROC(self._pane)  # have to live as long as the window
        try:
            if not self.ctl.SetWindowSubclass(hwnd, self.procs[0], 1, 0):
                raise OSError("not the thread of the window")
            self.on = True
            self.dark()
            self.pane = self.user.CreateWindowExW(0x280000, "STATIC", None, 0x50000000, 0, 0, 0, 0, hwnd, None, None, None)  # layered, without a picture of its own: clear
            if not (self.pane and self.user.SetLayeredWindowAttributes(self.pane, 0, 255, 2) and self.ctl.SetWindowSubclass(self.pane, self.procs[1], 1, 0)):
                raise OSError("no pane for the buttons")
            self._frame()
            self.place()
        except Exception:
            self.detach()
            raise

    def _px(self, n):
        return round(n * self.user.GetDpiForWindow(self.hwnd) / 96)

    def _edge(self):  # the invisible border where the mouse changes the size
        dpi = self.user.GetDpiForWindow(self.hwnd)
        return self.user.GetSystemMetricsForDpi(33, dpi) + self.user.GetSystemMetricsForDpi(92, dpi)

    def _strip(self):
        return 0 if self.user.IsZoomed(self.hwnd) else self._px(EDGE)

    def _frame(self):
        self.user.SetWindowPos(self.hwnd, None, 0, 0, 0, 0, 0x37)  # measure the frame again

    def dark(self, *_):
        """The thin line around the window fits the page, also when Windows is light."""
        self.dwm.DwmSetWindowAttribute(self.hwnd, 20, ctypes.byref(ctypes.c_int(1)), 4)

    def detach(self):
        """Back to the title bar of Windows."""
        if self.on:
            self.on = False
            self.ctl.RemoveWindowSubclass(self.hwnd, self.procs[0], 1)
        if self.pane:
            self.user.DestroyWindow(self.pane)
        self._frame()

    def buttons(self) -> tuple[int, int]:
        """Width and height of the three buttons, from the right top corner of the page."""
        return self.size or (self._px(BUTTONS), self._px(HEIGHT))

    def place(self, size=None):
        """The pane covers the buttons and the top edge, the rest of it is cut away."""
        self.size = size or self.size
        c = w.RECT()
        self.user.GetClientRect(self.hwnd, ctypes.byref(c))
        if not (c.right and self.pane):
            return  # minimized
        bw, bh = self.buttons()
        a, b = self.gdi.CreateRectRgn(0, 0, c.right, self._strip()), self.gdi.CreateRectRgn(c.right - bw, 0, c.right, bh)
        self.gdi.CombineRgn(a, a, b, 2)
        self.gdi.DeleteObject(b)
        self.user.SetWindowPos(self.pane, None, 0, 0, c.right, bh, 0x10)  # above the page
        if not self.user.SetWindowRgn(self.pane, a, False):
            self.gdi.DeleteObject(a)  # otherwise it belongs to Windows from here

    def look(self) -> str:
        """How the buttons look now, as classes for #win in topbar.css."""
        over = self.over and "over-" + NAMES[self.over]
        return " ".join(filter(None, (self.user.IsZoomed(self.hwnd) and "zoomed", not self.active and "away", over, over and self.down == self.over and "down")))

    def _tell(self):
        now = self.look()
        if now != self.told:
            self.told = now
            self.changed(now)

    def _proc(self, h, m, wp, lp, _id, _data):
        """Messages of the window."""
        top = ctypes.cast(lp, ctypes.POINTER(w.RECT))[0].top if m == NCCALCSIZE and wp else None
        res = self.ctl.DefSubclassProc(h, m, wp, lp)
        try:
            if top is not None:  # the page starts where the title bar of Windows would be
                ctypes.cast(lp, ctypes.POINTER(w.RECT))[0].top = top + (self._edge() if self.user.IsZoomed(h) else 0)
            elif m == DPICHANGED:
                self._frame()
                self.place()
            elif m == SIZE:
                self.place()
                self._tell()
            elif m == NCACTIVATE:
                self.active = bool(wp)
                self._tell()
            elif m == NCDESTROY:
                self.on = False
                self.ctl.RemoveWindowSubclass(h, self.procs[0], 1)
        except Exception:
            log.exception("title bar")
        return res

    def _pane(self, h, m, wp, lp, _id, _data):
        """Messages of the pane: the mouse on a button or on the top edge."""
        try:
            if m == NCHITTEST:
                r = w.RECT()
                self.user.GetWindowRect(h, ctypes.byref(r))
                x, y = ctypes.c_short(lp & 0xFFFF).value - r.left, ctypes.c_short((lp >> 16) & 0xFFFF).value - r.top  # both can be negative on a second monitor
                return hit(x, y, r.right - r.left, self.buttons()[0], self._strip())
            if m in (MOVE, LEAVE):
                self.over = wp if m == MOVE and wp in NAMES else None
                if not self.over:
                    self.down = None
                elif m == MOVE:
                    self.user.TrackMouseEvent(ctypes.byref(Track(ctypes.sizeof(Track), 0x12, h, 0)))  # tell when it leaves
                self._tell()
            elif m in (DOWN, DOUBLE, UP, RIGHT_DOWN, RIGHT_UP):
                if wp not in NAMES:
                    return self.user.SendMessageW(self.hwnd, m, wp, lp)  # the top edge: Windows changes the height
                if m == UP and self.down == wp:
                    self.over = self.down = None
                    self._tell()
                    self.press(wp)
                elif m in (DOWN, DOUBLE):
                    self.over = self.down = wp
                    self._tell()
                return 0
            elif m == NCDESTROY:
                self.pane = None
                self.ctl.RemoveWindowSubclass(h, self.procs[1], 1)
        except Exception:
            log.exception("title bar")
        return self.ctl.DefSubclassProc(h, m, wp, lp)

    def press(self, button):
        """Like a click on the button of Windows, with its animation."""
        self.user.PostMessageW(self.hwnd, SYSCOMMAND, {MINIMIZE: 0xF020, CLOSE: 0xF060}.get(button, 0xF120 if self.user.IsZoomed(self.hwnd) else 0xF030), 0)


def attach(window, app):
    """Give a pywebview window its own title bar. app.bar: whether the page is the title bar, app.place: takes the size of its buttons."""
    def before_show():  # runs on the thread of the window, before anything is visible
        from System import Action
        form = window.native
        view = form.browser.webview

        def later(fn):  # on the thread of the window, and not in the middle of a message of Windows
            if form.IsHandleCreated and not form.IsDisposed:
                form.BeginInvoke(Action(fn))

        def tell():
            if not view.IsDisposed and view.CoreWebView2 is not None:
                view.CoreWebView2.ExecuteScriptAsync("window.ownBar?.(%s)" % json.dumps(bar.look() if bar.on else None))

        def ready(_sender, _args):
            try:
                view.CoreWebView2.Settings.IsNonClientRegionSupportEnabled = True  # app-region in topbar.css
            except Exception:  # WebView2 is too old: without this nobody could move the window
                log.warning("no title bar of its own", exc_info=True)
                app.bar, app.place = False, None
                bar.detach()
                later(tell)

        try:
            page = view.Handle  # made before the pane, so the pane is above it
            bar = TitleBar(form.Handle.ToInt64(), lambda look: later(tell))
        except Exception:
            return log.warning("no title bar of its own", exc_info=True)
        assert page
        app.bar = True
        app.place = lambda size: later(lambda: bar.on and bar.place(size))
        form.titlebar = bar
        form.update_title_bar_theme = bar.dark  # pywebview would follow Windows
        view.CoreWebView2InitializationCompleted += ready
        window.events.loaded += lambda: later(tell)  # what happened before the page could listen

    if sys.platform == "win32":
        window.events.before_show += before_show
