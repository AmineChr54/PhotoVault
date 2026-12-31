"""The app window: the local server shown in WebView2 (part of Windows 11)."""
import threading

from ..core import config, db, quarantine
from . import server


def main():
    import webview
    settings = config.Settings.load()
    conn = db.connect()
    quarantine.import_legacy_log(conn, settings)
    conn.close()
    srv, app, url = server.serve(settings)
    stop = threading.Event()

    def fresh():
        """After the window is up: look for new photos, then build missing previews."""
        app.scan({})
        app.jobs.thread.join()
        if not stop.is_set():
            app.warm_previews(stop)

    window = webview.create_window("Photo Vault", url, width=1360, height=880, min_size=(760, 520),
                                   background_color="#111112")
    window.events.loaded += lambda: None if stop.is_set() else _once(fresh)
    try:
        webview.start()
    finally:
        stop.set()
        app.jobs.cancel.set()
        if app.jobs.thread:
            app.jobs.thread.join(15)  # let a running copy or move finish its current file
        srv.shutdown()


_started = threading.Event()


def _once(fn):
    if not _started.is_set():
        _started.set()
        threading.Thread(target=fn, daemon=True).start()
