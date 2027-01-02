"""Learning who is who in a process of its own, behind everything else on this PC.

It is many seconds of pure arithmetic. In the process of the window every click had to wait for its turn in between. This process only reads
ai.db; what it found out is saved by the app, see learn.learn()."""
import json
import os
import subprocess
import sys
import threading

from . import learn, paths, store

_running, _lock = set(), threading.Lock()


def apart(conn, tell=None) -> dict | None:
    """learn.think() in another process. If that can't be started or breaks, here. tell(how far from 0 to 1, what it is doing)"""
    if paths.FROZEN:  # without numpy: there is nothing to learn with
        return learn.think(conn, tell)
    db = conn.execute("PRAGMA database_list").fetchone()[2]
    few = str(max(2, (os.cpu_count() or 4) // 2))
    env = {**os.environ, **dict.fromkeys(("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS"), few), "PYTHONIOENCODING": "utf-8"}
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    try:
        p = subprocess.Popen([sys.executable, "-m", "photovault.ai.think", db], cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))
    except OSError:
        return learn.think(conn, tell)
    with _lock:
        _running.add(p)
    out = None
    try:
        for line in p.stdout:
            try:
                out = json.loads(line)
            except ValueError:
                continue
            if "at" in out and tell:
                tell(out["at"], out["text"])
        p.wait()
    finally:
        with _lock:
            stopped = p not in _running
            _running.discard(p)
        p.stdout.close()
    if stopped:
        raise InterruptedError("Stopped")
    return out["result"] if p.returncode == 0 and out and "result" in out else learn.think(conn, tell)


def stop() -> None:
    """The app is closed. Nothing was written yet, so nothing is lost: it learns the next time."""
    with _lock:
        those = list(_running)
        _running.clear()
    for p in those:
        p.kill()


def main(db) -> None:
    say = lambda d: print(json.dumps(d, separators=(",", ":")), flush=True)
    conn = store.connect(db)
    try:
        say({"result": learn.think(conn, lambda at, text: say({"at": round(at, 3), "text": text}))})
    finally:
        conn.close()


if __name__ == "__main__":
    main(sys.argv[1])
