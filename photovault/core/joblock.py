"""One long job at a time, across every Photo Vault window on this PC.

An operating-system lock on a small file: Windows releases it by itself if a process dies, so it can never get stuck.
Something the user does must not wait for hours: it asks for the lock with hold(wait), and a very long job looks at
wanted() between two files and lets it go first with give_way()."""
import contextlib
import os
import threading
import time

from . import config


class Busy(RuntimeError):
    pass


def _lock(f):
    if os.name == "nt":
        import msvcrt
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(f):
    if os.name == "nt":
        import msvcrt
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(f, fcntl.LOCK_UN)


_mine = threading.local()  # the file of the lock this thread holds


def _open(name):
    os.makedirs(config.APP_DIR, exist_ok=True)
    return open(os.path.join(config.APP_DIR, name), "a+b")


def _try(f) -> bool:
    try:
        _lock(f)
        return True
    except OSError:
        return False


@contextlib.contextmanager
def hold(wait=0., cancel=None):
    """Hold the lock for a whole job. If any window is running one already, wait this many seconds for it, then raise Busy.
    Raises InterruptedError if cancel is set meanwhile."""
    with _open("job.lock") as f:
        if not _try(f) and not (wait and _queue(f, wait, cancel)):
            raise Busy("Another Photo Vault window is still working. Try again when it is done.")
        _mine.file = f
        try:
            yield
        finally:
            _mine.file = None
            with contextlib.suppress(OSError):  # stopped while another job had it
                _unlock(f)


def _queue(f, wait, cancel) -> bool:
    end, asked, w = time.monotonic() + wait, False, None
    try:
        while time.monotonic() < end:
            if cancel is not None and cancel.is_set():
                raise InterruptedError
            if w is None:
                with contextlib.suppress(OSError):  # a virus scanner can have it for a moment
                    w = _open("job.want")
            asked = asked or w is not None and _try(w)
            if _try(f):
                return True
            time.sleep(.05)
        return False
    finally:
        if w is not None:
            with contextlib.suppress(OSError):
                if asked:
                    _unlock(w)
            w.close()


def wanted() -> bool:
    """Is anybody waiting in hold(wait) for the lock of this thread?"""
    if getattr(_mine, "file", None) is None:
        return False
    with contextlib.suppress(OSError), _open("job.want") as w:  # can't be read right now: asked again soon
        if not _try(w):
            return True
        _unlock(w)
    return False


def held() -> bool:
    """Does this thread have the lock right now? Not after give_way() was stopped."""
    return getattr(_mine, "file", None) is not None


def give_way(cancel=None) -> bool:
    """In a job that holds the lock and has nothing half done: let whoever waits go first, and go on when they are done.
    It never comes back without the lock, except with InterruptedError if cancel is set meanwhile: then held() is False."""
    f = getattr(_mine, "file", None)
    if f is None or not wanted():
        return False
    _mine.file = None
    _unlock(f)
    while True:
        if cancel is not None and cancel.is_set():
            raise InterruptedError
        time.sleep(.05)
        _mine.file = f  # wanted() only answers who has the lock
        try:
            if not wanted() and _try(f):  # not before they have it
                f = None
                return True
        finally:
            if f is not None:
                _mine.file = None
