"""The app window: the local server shown in WebView2 (part of Windows 11)."""
import ctypes
import os
import sys
import threading

from ..core import config, db, quarantine
from ..ai import think
from . import server, titlebar


ICON = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))), "icon.ico")


def main():
    import webview
    conn = db.connect()
    quarantine.import_legacy_log(conn, config.Settings.load())
    conn.close()
    srv, app, url = server.serve()
    stop = threading.Event()

    def fresh():
        """After the window is up: look for new photos, then build missing previews."""
        threading.Thread(target=app.keep_ready, args=(stop,), daemon=True).start()
        threading.Thread(target=lambda: app.finder.load(app.ai), daemon=True).start()  # so the first search is quick
        app.scan({})
        if app.jobs.thread:
            app.jobs.thread.join()
        if not stop.is_set():
            app.warm_previews(stop)

    window = webview.create_window("Photo Vault", url, width=1360, height=880, min_size=(760, 520),
                                   background_color="#12160a")
    titlebar.attach(window, app)
    app.pick_folder = lambda: next(iter(window.create_file_dialog(webview.FileDialog.FOLDER) or ()), None)
    window.events.loaded += lambda: None if stop.is_set() else _once(fresh)
    if os.name == "nt":  # an app of its own on the taskbar, not one of Python's windows
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PhotoVault.App")
    try:
        webview.start(icon=ICON)
    finally:
        stop.set()
        think.stop()
        app.short.close()
        app.jobs.close()
        app.encoder.close()
        app.finder.close()
        srv.shutdown()


_started = threading.Event()


def _once(fn):
    if not _started.is_set():
        _started.set()
        threading.Thread(target=fn, daemon=True).start()
