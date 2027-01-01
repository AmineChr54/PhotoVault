"""Takes back what was just said about people: names, labels, hiding, joining two people, circles.

It compares the few tables that know people before and after a change and keeps the difference, in memory and only for the last
changes. Undo puts exactly those rows back, and only if nothing else has touched them. Faces named by hand since then stay."""
import sqlite3
import threading

from . import circles, family, learn

# what has to be as the change left it, by row number, because the order of names and of brothers and sisters counts
STRICT = {"person": ("name", "hidden", "kind"), "alias": ("person_id", "name"), "family": ("a", "b", "kind"), "circle": ("name",)}
# the rest: what the change added goes, what it took away comes back
LOOSE = {"not_person": ("face_id", "person_id"), "question": ("face_id", "person_id", "score"), "same_person": ("a", "b", "score"), "not_same": ("a", "b"),
         "family_new": ("id",), "circle_person": ("circle", "person"), "not_circle": ("id", "person"), "ask_later": ("face_id", "until"), "apart": ("face_id", "split", "side"), "meta": ("key", "value")}
WHO = {"person_id", "a", "b", "person"}  # columns that mean a person
KEEP = 30
CHANGED = "Something else was changed since then"


def _look(conn) -> dict:
    out = {t: {r[0]: tuple(r)[1:] for r in conn.execute(f"SELECT rowid, {', '.join(c)} FROM {t}")} for t, c in STRICT.items()}
    out |= {t: {tuple(r) for r in conn.execute(f"SELECT {', '.join(c)} FROM {t}" + (" WHERE key='family_me'" if t == "meta" else ""))} for t, c in LOOSE.items()}
    out["face"] = {r[0]: tuple(r)[1:] for r in conn.execute("SELECT id, person_id, manual, rejected, cluster FROM face")}
    return out


class Log:
    def __init__(self):
        self.lock, self.last, self.n = threading.Lock(), [], 0

    def run(self, conn, fn) -> tuple:
        """(what fn() returns, number for undo() or None if nothing changed)"""
        for m in (family, learn, circles):
            m.ready(conn)
        with self.lock:
            try:
                conn.execute("BEGIN IMMEDIATE")
                was = _look(conn)
                out = fn()
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            now = _look(conn)
            diff = {t: {k: (was[t].get(k), now[t].get(k)) for k in was[t].keys() | now[t].keys() if was[t].get(k) != now[t].get(k)} for t in STRICT}
            diff |= {t: (was[t] - now[t], now[t] - was[t]) for t in LOOSE}
            diff["face"] = {k: (v, now["face"][k]) for k, v in was["face"].items() if k in now["face"] and now["face"][k] != v}
            if not any(any(d) if isinstance(d, tuple) else d for d in diff.values()):
                return out, None
            self.n += 1
            self.last = [*self.last[1 - KEEP:], (self.n, diff, {i: p[0] for i, p in now["person"].items()})]
            return out, self.n

    def undo(self, conn, n: int) -> None:
        """Take the last change back, then the one before it can be taken back too."""
        with self.lock:
            if not self.last or self.last[-1][0] != n:
                raise ValueError(CHANGED)
            try:
                with conn:
                    conn.execute("BEGIN IMMEDIATE")
                    _back(conn, *self.last[-1][1:])
            except sqlite3.IntegrityError:  # somebody else has the name or the place by now
                raise ValueError(CHANGED) from None
            self.last.pop()


def _back(conn, diff, names) -> None:
    people = diff["person"]
    for t, c in STRICT.items():
        for k, (_, after) in diff[t].items():
            r = conn.execute(f"SELECT {', '.join(c)} FROM {t} WHERE rowid=?", (k,)).fetchone()
            if (tuple(r) if r else None) != after:
                raise ValueError(CHANGED)
    now = dict(conn.execute("SELECT id, name FROM person").fetchall())

    def known(i):  # an id can belong to somebody else by now. Nobody has number 0
        return not i or people.get(i, (None, None))[0] is not None or i in now and now[i] == names.get(i)
    again = {t: [(k, *b) for k, (b, _) in diff[t].items() if b] for t in STRICT if t != "person"}
    for t, c in (*((t, ("rowid", *STRICT[t])) for t in again), *LOOSE.items()):
        for row in again.get(t) or (diff[t][0] if t in LOOSE else ()):
            if not all(known(v) for name, v in zip(c, row) if name in WHO):
                raise ValueError(CHANGED)
    if not all(known(b[0]) for b, _ in diff["face"].values()):
        raise ValueError(CHANGED)

    done = sum(conn.execute("UPDATE face SET person_id=?, manual=?, rejected=?, cluster=? WHERE id=? AND person_id IS ? AND manual=? AND rejected=?",
                            (*b, k, *a[:3])).rowcount for k, (b, a) in diff["face"].items())
    if diff["face"] and not done:
        raise ValueError(CHANGED)
    for k, (b, a) in people.items():
        if b is None:  # whoever was found by likeness with that name only
            conn.execute("UPDATE face SET person_id=NULL, cluster=-1 WHERE person_id=? AND manual=0", (k,))
        if b is None and not conn.execute("SELECT 1 FROM face WHERE person_id=?", (k,)).fetchone():
            conn.execute("DELETE FROM person WHERE id=?", (k,))
    for k, (b, a) in people.items():
        if b and a:
            conn.execute("UPDATE person SET name=?, hidden=?, kind=? WHERE id=?", (*b, k))
        elif b:
            conn.execute("INSERT INTO person(id, name, hidden, kind) VALUES (?,?,?,?)", (k, *b))
    for t, rows in again.items():
        conn.executemany(f"DELETE FROM {t} WHERE rowid=?", [(k,) for k in diff[t]])
        conn.executemany(f"INSERT INTO {t}(rowid, {', '.join(STRICT[t])}) VALUES (?{',?' * len(STRICT[t])})", rows)
    for t, c in LOOSE.items():
        gone, new = diff[t]
        conn.executemany(f"DELETE FROM {t} WHERE {' AND '.join(f'{x} IS ?' for x in c)}", new)
        conn.executemany(f"INSERT OR IGNORE INTO {t}({', '.join(c)}) VALUES ({','.join('?' * len(c))})", gone)
    conn.execute("DELETE FROM meta WHERE key='family_before'")  # an older change of the tree knows other people by these numbers
