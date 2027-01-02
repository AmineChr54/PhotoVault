"""What the pages were told lately. As long as nothing is written to the databases, the answer to the same question is the same, so it is
given again at once instead of being worked out again. Nobody has to report a change: SQLite tells a connection about the writes of all others."""
import contextlib
import os
import sqlite3
import threading
import time


class Answers:
    LONGEST = 300  # seconds: "ask me later" ends without anything being written
    MOST = 24      # answers that are kept

    def __init__(self, files, ai):
        """Paths of library.db and ai.db."""
        self.paths, self.conns = (files, ai), {}
        self.lock, self.gates, self.kept = threading.Lock(), {}, {}

    def stamp(self) -> tuple:
        """Another one whenever something was written: (library.db, ai.db)"""
        with self.lock:
            return tuple(self._version(p) for p in self.paths)

    def _version(self, path):
        if path not in self.conns:
            if not os.path.exists(path):  # no AI yet: it is not made here
                return None
            self.conns[path] = sqlite3.connect(path, timeout=30, check_same_thread=False)  # never writes, or it would not notice that
        return self.conns[path].execute("PRAGMA data_version").fetchone()[0]

    def get(self, key, make, ai=True) -> bytes:
        """The answer make() gave before, if nothing was written since. ai: does it also depend on ai.db? Asked twice at a time, it is made once."""
        with self.lock:
            gate = self.gates.setdefault(key, threading.Lock())
        with gate:
            now = self.stamp()[:1 + ai]  # before reading: what is written meanwhile makes the answer old
            had = self.kept.get(key)
            if had and had[0] == now and time.monotonic() - had[1] < self.LONGEST:
                return had[2]
            out = make()
            with self.lock:
                self.kept.pop(key, None)
                self.kept[key] = now, time.monotonic(), out
                while len(self.kept) > self.MOST:
                    del self.kept[next(iter(self.kept))]
            return out

    def old(self) -> list:
        """What was asked for and is out of date, the last one first."""
        now = self.stamp()
        with self.lock:
            return [k for k, v in reversed(list(self.kept.items())) if v[0] != now[:len(v[0])]]

    def forget(self, key) -> None:
        with self.lock:
            self.kept.pop(key, None)

    def close(self) -> None:
        with self.lock:
            for c in self.conns.values():
                with contextlib.suppress(sqlite3.Error):
                    c.close()
            self.conns = {}
