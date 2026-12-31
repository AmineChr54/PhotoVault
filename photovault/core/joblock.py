"""One long job at a time, across every Photo Vault window on this PC.

An operating-system lock on a small file: Windows releases it by itself if a process dies, so it can never get stuck."""
import contextlib
import os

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


@contextlib.contextmanager
def hold():
    """Hold the lock for a whole job. Raises Busy if any window is already running one."""
    os.makedirs(config.APP_DIR, exist_ok=True)
    with open(os.path.join(config.APP_DIR, "job.lock"), "a+b") as f:
        try:
            _lock(f)
        except OSError:
            raise Busy("Another Photo Vault window is still working. Try again when it is done.") from None
        try:
            yield
        finally:
            _unlock(f)
