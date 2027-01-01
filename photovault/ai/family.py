"""The family tree: who is whose parent and partner. It connects people from people.py; somebody without photos, or whose name
nobody knows, can have a place too. Only SQL, used by the interface. Every change can be taken back once, see undo()."""
import json
import re

from . import people
from .people import _whole, _write

SCHEMA = (
    # parent: a is a parent of b. partner: kept once, the smaller id first
    "CREATE TABLE IF NOT EXISTS family (a INTEGER NOT NULL, b INTEGER NOT NULL, kind TEXT NOT NULL CHECK (kind IN ('parent','partner')), "
    "PRIMARY KEY (a, b, kind), CHECK (a<>b))",
    "CREATE INDEX IF NOT EXISTS ix_family_b ON family(b)",
    # people that were made here, not from faces: they go away again with their place, unless photos of them turned up
    "CREATE TABLE IF NOT EXISTS family_new (id INTEGER PRIMARY KEY)",
    "CREATE TRIGGER IF NOT EXISTS family_goes_with_person AFTER DELETE ON person BEGIN "
    "DELETE FROM family WHERE a=OLD.id OR b=OLD.id; DELETE FROM family_new WHERE id=OLD.id; "
    "DELETE FROM meta WHERE key='family_me' AND CAST(value AS INTEGER)=OLD.id; END",
)
ROLES = ("parent", "partner", "child", "sibling")
UNKNOWN = re.compile(people.EMPTY)  # the name of somebody whose name is not known; the page shows a question mark

PARENT = ("dad", "daddy", "father", "papa", "baba", "mom", "mommy", "mum", "mummy", "mother", "mama")
SIBLING = ("brother", "sister", "twin brother", "twin sister", "little brother", "little sister", "big brother", "big sister")
OTHER = ("cousin", "niece", "nephew", "aunt", "auntie", "uncle", "grandma", "grandmother", "grandpa", "grandfather", "son", "daughter",
         "husband", "wife", "half brother", "half sister", "stepfather", "stepmother", "stepbrother", "stepsister", "godfather",
         "godmother", "brother in law", "sister in law", "father in law", "mother in law")
_ANY = "|".join(sorted(map(re.escape, PARENT + SIBLING + OTHER), key=len, reverse=True))
NOTE = re.compile(rf"(?:\b(?:my|our)\s+(?:{_ANY})\b.*)|(?:\b(?:{_ANY})\s+of\b.*)|(?:^(?:{_ANY})$)", re.I)


def ready(conn) -> None:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='family_goes_with_person'").fetchone():
        for sql in SCHEMA:
            conn.execute(sql)


# ---------- reading ----------
def _meta(conn, key):
    r = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r["value"] if r else None


def _set_meta(conn, key, value) -> None:
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (key, str(value)))


def me(conn) -> int | None:
    r = conn.execute("SELECT id FROM person WHERE id=CAST(? AS INTEGER)", (_meta(conn, "family_me") or 0,)).fetchone()
    return r["id"] if r else None


def _parents(conn, pid) -> list:
    return [r["a"] for r in conn.execute("SELECT a FROM family WHERE b=? AND kind='parent' ORDER BY rowid", (pid,))]


def _children(conn, pid) -> list:
    return [r["b"] for r in conn.execute("SELECT b FROM family WHERE a=? AND kind='parent' ORDER BY rowid", (pid,))]


def _partners(conn, pid) -> list:
    return [r["p"] for r in conn.execute("SELECT CASE a WHEN ?1 THEN b ELSE a END p FROM family WHERE kind='partner' AND ?1 IN (a, b) ORDER BY rowid",
                                         (pid,))]


def in_tree(conn) -> set:
    out = {i for r in conn.execute("SELECT a, b FROM family") for i in (r["a"], r["b"])}
    return out | ({me(conn)} - {None})


def _name(conn, pid) -> str:
    """For messages."""
    r = conn.execute("SELECT name, hidden FROM person WHERE id=?", (pid,)).fetchone()
    if not r:
        raise ValueError("That person is not there any more")
    return "This person" if r["hidden"] or UNKNOWN.fullmatch(r["name"]) else shown(r["name"])


def _is_unknown(conn, pid) -> bool:
    r = conn.execute("SELECT name FROM person WHERE id=?", (pid,)).fetchone()
    return bool(r and UNKNOWN.fullmatch(r["name"]))


def note_of(name: str, also=()) -> str:
    """What the user wrote about how somebody belongs to the family: "my cousin", or "" ."""
    parts = [x.strip(" ()") for x in (*also, *re.split(r"[,;()]", name))]
    return next((m[0].strip() for x in parts if x and (m := NOTE.search(x))), "")


def shown(name: str) -> str:
    """The name without such a note: "Ann (my cousin)" is Ann."""
    out = re.sub(r"\(([^()]*)\)", lambda m: "" if note_of(m[1]) else m[0], name)
    out = ", ".join(x for x in (" ".join(p.split()) for p in out.split(",")) if x and ("," not in out or not note_of(x)))
    return out or name


def _find(conn, text):
    """The person called that, also if a note is behind their name."""
    pid = people.find_person(conn, text)
    if pid is None:
        same = [r["id"] for r in conn.execute("SELECT id, name FROM person WHERE hidden=0") if shown(r["name"]).casefold() == text.casefold()]
        if len(same) > 1:
            raise ValueError(f"{len(same)} people are called {text}. Type the whole name")
        pid = same[0] if same else None
    return pid


def _means(note: str) -> str | None:
    """parent or sibling of the user, if the note says exactly that. Whose child a cousin or a niece is, it does not say."""
    word = re.sub(r"^(?:my|our)\s+", "", note.strip().casefold()).replace("-", " ").strip()
    return "parent" if word in PARENT else "sibling" if word in SIBLING else None


def _noted(conn, leave_out) -> list:
    """[(row, note)] of everyone with such a note who is not in leave_out, most photos first."""
    also = {}
    for r in conn.execute("SELECT person_id, name FROM alias ORDER BY rowid"):
        also.setdefault(r["person_id"], []).append(r["name"])
    rows = conn.execute("SELECT p.id, p.name, COUNT(DISTINCT f.hash) photos FROM person p LEFT JOIN face f ON f.person_id=p.id AND f.rejected=0 "
                        "WHERE p.hidden=0 GROUP BY p.id ORDER BY photos DESC, p.id").fetchall()
    return [(r, n) for r in rows if r["id"] not in leave_out and (n := note_of(r["name"], also.get(r["id"], ())))]


def _face(conn, pid):
    return next(iter(people.person_faces(conn, pid, 1)), None)


def suggest_start(conn) -> dict | None:
    """What the notes say for certain: {"me", "parents", "siblings"}, each {id, name, note, face}. A proposal, nothing is saved.
    None if there is nothing to propose."""
    ready(conn)
    who = me(conn)
    if who is None:
        r = conn.execute("SELECT p.id FROM person p LEFT JOIN alias a ON a.person_id=p.id WHERE p.hidden=0 "
                         "AND (lower(p.name) IN ('me','myself') OR lower(a.name) IN ('me','myself')) ORDER BY p.id").fetchone()
        who = r["id"] if r else None
    noted = [(r, n) for r, n in _noted(conn, in_tree(conn) | {who}) if _means(n)]
    room = 2 - (len([p for p in _parents(conn, who) if not _is_unknown(conn, p)]) if who else 0)

    def pick(what, most=None):
        return [{"id": r["id"], "name": shown(r["name"]), "note": n, "face": _face(conn, r["id"])} for r, n in noted if _means(n) == what][:most]
    out = {"me": who and {"id": who, "name": _name(conn, who), "face": _face(conn, who)}, "parents": pick("parent", max(0, room)), "siblings": pick("sibling")}
    return out if out["parents"] or out["siblings"] else None


def tree(conn) -> dict:
    """{"me": id or None,
        "people": [{id, name, full, also, face, photos, unknown, hidden}], full is the name with notes. Unknown and hidden people have None,
        "links": [[a, b, kind]], "waiting": [{id, name, note, face}]: not in the tree, but a note says they are family,
        "start": see suggest_start()}"""
    ready(conn)
    ids, out = in_tree(conn), []
    for i in sorted(ids):
        r = conn.execute("SELECT p.name, p.hidden, COUNT(DISTINCT f.hash) photos FROM person p LEFT JOIN face f ON f.person_id=p.id AND f.rejected=0 "
                         "WHERE p.id=? GROUP BY p.id", (i,)).fetchone()
        if not r:
            continue
        unknown, hidden = bool(UNKNOWN.fullmatch(r["name"])), bool(r["hidden"])
        out.append({"id": i, "name": None if unknown or hidden else shown(r["name"]), "full": None if unknown or hidden else r["name"], "also": [] if hidden else people.also_called(conn, i),
                    "face": None if hidden else _face(conn, i), "photos": 0 if hidden else r["photos"], "unknown": unknown, "hidden": hidden})
    return {"me": me(conn), "people": out,
            "links": [[r["a"], r["b"], r["kind"]] for r in conn.execute("SELECT a, b, kind FROM family ORDER BY rowid")],
            "waiting": [{"id": r["id"], "name": shown(r["name"]), "note": n, "face": _face(conn, r["id"])} for r, n in _noted(conn, ids)],
            "start": suggest_start(conn)}


# ---------- changing, inside a transaction ----------
def _begin(conn) -> int:
    """Remember how it was, for undo(). Returns the number of this change."""
    ready(conn)
    _write(conn)
    n = int(_meta(conn, "family_change") or 0) + 1
    _set_meta(conn, "family_change", n)
    _set_meta(conn, "family_before", json.dumps({
        "links": [[r["a"], r["b"], r["kind"]] for r in conn.execute("SELECT a, b, kind FROM family ORDER BY rowid")], "me": _meta(conn, "family_me"),
        "new": [[r["id"], r["name"]] for r in conn.execute("SELECT p.id, p.name FROM family_new n JOIN person p ON p.id=n.id")], "names": {},
        "also": [[r["person_id"], r["name"]] for r in conn.execute("SELECT person_id, name FROM alias WHERE person_id IN (SELECT id FROM family_new) ORDER BY rowid")],
        "people": {i: conn.execute("SELECT name FROM person WHERE id=?", (i,)).fetchone()["name"] for i in in_tree(conn)}}))
    return n


def _make(conn, name=None) -> int:
    if name is None:
        have, n = {r["name"] for r in conn.execute("SELECT name FROM person")}, 1
        while f"? {n}" in have:
            n += 1
        name = f"? {n}"
    pid = conn.execute("INSERT INTO person(name) VALUES (?)", (name,)).lastrowid
    conn.execute("INSERT INTO family_new(id) VALUES (?)", (pid,))
    return pid


def _above(conn, pid) -> set:
    """Everybody pid comes from."""
    out, todo = set(), [pid]
    while todo:
        for p in _parents(conn, todo.pop()):
            if p not in out:
                out.add(p)
                todo.append(p)
    return out


def _connect(conn, a, b, kind) -> None:
    first, second = _name(conn, a), _name(conn, b)
    if a == b:
        raise ValueError("Nobody can be related to themselves")
    if kind == "partner":
        if conn.execute("SELECT 1 FROM family WHERE kind='parent' AND ((a=?1 AND b=?2) OR (a=?2 AND b=?1))", (a, b)).fetchone():
            raise ValueError(f"{first} and {second} are parent and child already")
        a, b = sorted((a, b))
    elif kind == "parent":
        if b in _partners(conn, a):
            raise ValueError(f"{first} and {second} are partners already")
        if a == b or b in _above(conn, a):
            raise ValueError(f"{first} comes from {second}, so it can't be the other way round too")
        have = _parents(conn, b)
        if a not in have and len(have) >= 2:
            raise ValueError(f"{second} has two parents already")
    else:
        raise ValueError("Unknown kind of relation")
    conn.execute("INSERT OR IGNORE INTO family(a, b, kind) VALUES (?,?,?)", (a, b, kind))


def _move(conn, src, dst) -> None:
    """dst takes the places of src. What would make no sense is left out."""
    links = [(r["a"], r["b"], r["kind"]) for r in conn.execute("SELECT a, b, kind FROM family WHERE ? IN (a, b) ORDER BY rowid", (src,))]
    conn.execute("DELETE FROM family WHERE ? IN (a, b)", (src,))
    for a, b, kind in links:
        try:
            _connect(conn, dst if a == src else a, dst if b == src else b, kind)
        except ValueError:
            pass


def _replace(conn, unknown, pid) -> None:
    _move(conn, unknown, pid)
    if me(conn) == unknown:
        _set_meta(conn, "family_me", pid)
    people.take_over(conn, unknown, pid)


def _tidy(conn, who=()) -> None:
    """Question marks nobody hangs on go away, and those of `who` who have no photos and no place any more. Nobody else with a
    name is ever removed."""
    def holds(pid):  # somebody without photos may have no other place than next to this question mark
        return any(not _is_unknown(conn, p) and conn.execute("SELECT 1 FROM family_new WHERE id=?", (p,)).fetchone()
                   for p in _parents(conn, pid) + _partners(conn, pid))

    while True:
        gone = [r["id"] for r in conn.execute(
            "SELECT p.id, p.name FROM family_new n JOIN person p ON p.id=n.id WHERE NOT EXISTS (SELECT 1 FROM face WHERE person_id=p.id) "
            "AND p.id<>CAST(COALESCE((SELECT value FROM meta WHERE key='family_me'),'0') AS INTEGER)").fetchall()
                if (not _children(conn, r["id"]) and not holds(r["id"]) if UNKNOWN.fullmatch(r["name"])
                    else r["id"] in who and not conn.execute("SELECT 1 FROM family WHERE ? IN (a, b)", (r["id"],)).fetchone())]
        if not gone:
            return
        conn.executemany("DELETE FROM person WHERE id=?", [(i,) for i in gone])


def _as_parent(conn, pid, child) -> int:
    """pid becomes a parent of child. They take the place of an unknown one. Brothers and sisters who have only the same one
    parent get them too. Returns how many others did."""
    have = _parents(conn, child)
    unknown = [p for p in have if _is_unknown(conn, p)]
    if pid in have:
        raise ValueError(f"{_name(conn, pid)} is a parent of {_name(conn, child)} already")
    if unknown and not _is_unknown(conn, pid):
        theirs = _children(conn, unknown[0])
        if pid == child or any(pid == c or c in _above(conn, pid) for c in theirs):
            raise ValueError(f"{_name(conn, pid)} comes from {_name(conn, child)}'s family, so they can't be the parent")
        _replace(conn, unknown[0], pid)
        return len(theirs) - 1
    _connect(conn, pid, child, "parent")
    others = [c for c in _children(conn, have[0]) if c != child and _parents(conn, c) == have and c != pid and c not in _above(conn, pid)] if len(have) == 1 else []
    for c in others:
        _connect(conn, pid, c, "parent")
    return len(others)


def _as_sibling(conn, pid, other) -> None:
    """Both get the same parents."""
    if pid == other:
        raise ValueError("Nobody can be related to themselves")
    _name(conn, pid)
    both = list(dict.fromkeys(_parents(conn, other) + _parents(conn, pid)))
    for u in [p for p in both if _is_unknown(conn, p)]:
        if len(both) <= (1 if _parents(conn, other) and _parents(conn, pid) else 2):
            break
        both.remove(u)  # an unknown one is one of the others
        known = [p for p in both if not _is_unknown(conn, p) and not set(_children(conn, u)) & set(_children(conn, p))] or both
        _replace(conn, u, known[0])
    if len(both) > 2:
        raise ValueError(f"{_name(conn, pid)} and {_name(conn, other)} have different parents already")
    for p in both or [_make(conn)]:
        for c in (other, pid):
            if p not in _parents(conn, c):
                _connect(conn, p, c, "parent")


def _of_one(conn, pid, other) -> list:
    """The children of pid who have no second parent, or an unknown one, and could be children of `other` too."""
    return [c for c in _children(conn, pid) if c != other and c not in _above(conn, other) and c not in _partners(conn, other) and other not in _parents(conn, c)
            and len([p for p in _parents(conn, c) if not _is_unknown(conn, p)]) < 2]


def _put(conn, pid, to, role, other=None) -> int:
    if role == "parent":
        return _as_parent(conn, pid, to)
    if role == "partner":
        _connect(conn, pid, to, "partner")
    elif role == "sibling":
        _as_sibling(conn, pid, to)
    elif role == "child":
        partners, have = _partners(conn, to), _parents(conn, pid)
        if other is not None:
            if other and other not in partners:
                raise ValueError("They are not partners any more")
            partners = [other] if other else []  # 0: with somebody else
        if to in have:
            raise ValueError(f"{_name(conn, pid)} is a child of {_name(conn, to)} already")
        if have and _is_unknown(conn, have[0]):
            return _as_parent(conn, to, pid)
        _connect(conn, to, pid, "parent")
        if not have and len(partners) == 1 and partners[0] != pid and pid not in _above(conn, partners[0]):
            _connect(conn, partners[0], pid, "parent")
    else:
        raise ValueError("Unknown kind of relation")
    return 0


# ---------- what the page calls. Each returns {"change": number for undo(), ...} ----------
@_whole
def set_me(conn, pid: int) -> dict:
    _name(conn, pid)
    n = _begin(conn)
    _set_meta(conn, "family_me", pid)
    return {"change": n}


@_whole
def link(conn, a: int, b: int, kind: str) -> dict:
    """kind parent: a is a parent of b. kind partner: in any order."""
    n = _begin(conn)
    _connect(conn, a, b, kind)
    return {"change": n}


@_whole
def unlink(conn, a: int, b: int, kind: str) -> dict:
    n = _begin(conn)
    if kind == "partner":
        a, b = sorted((a, b))
    if not conn.execute("DELETE FROM family WHERE a=? AND b=? AND kind=?", (a, b, kind)).rowcount:
        raise ValueError("They are not connected any more")
    _tidy(conn, (a, b))
    return {"change": n}


@_whole
def share(conn, pid: int, other: int) -> dict:
    """The children of pid who have only this one parent are children of `other` as well. Returns also "children": how many."""
    n = _begin(conn)
    _name(conn, pid), _name(conn, other)
    if other not in _partners(conn, pid):
        raise ValueError("They are not partners any more")
    kids = _of_one(conn, pid, other)
    if not kids:
        raise ValueError("All their children have two parents already")
    for c in kids:
        conn.execute("DELETE FROM family WHERE b=? AND kind='parent' AND a<>? AND a IN (SELECT id FROM person WHERE name GLOB '[?] [0-9]*')", (c, pid))
        _connect(conn, other, c, "parent")
    _tidy(conn)
    return {"change": n, "children": len(kids)}


@_whole
def add(conn, to: int, role: str, name: str = "", person: int | None = None, other: int | None = None) -> dict:
    """Put somebody next to `to`, as their parent, partner, child or sibling: `person`, or whoever has this name, or somebody new.
    A parent without both is somebody whose name is not known. Returns also "id" and "others": brothers and sisters who got the same
    parent. other: for a child, which partner of `to` is the other parent, 0 for none of them. Without it a single partner is."""
    if role not in ROLES:
        raise ValueError("Unknown kind of relation")
    n, name = _begin(conn), " ".join(str(name or "").split())
    _name(conn, to)
    if person is None and role != "parent" and name in ("", "?"):
        raise ValueError("Type a name first")
    if person is None and name and name != "?":
        if re.search(r"[,;]", name):
            raise ValueError("Type one name only. Other names go under People")
        if UNKNOWN.fullmatch(name):
            raise ValueError("Type a name first")
        person = _find(conn, name)
        if person is not None and conn.execute("SELECT hidden FROM person WHERE id=?", (person,)).fetchone()["hidden"]:
            raise ValueError("A hidden person has this name. Show them again under People first")
    elif person is not None:
        _name(conn, person)
    pid = person if person is not None else _make(conn, name if name and name != "?" else None)
    others = _put(conn, pid, to, role, other)
    _tidy(conn)
    return {"change": n, "id": pid, "others": others,
            "share": [[a, b, len(_of_one(conn, a, b))] for a, b in ((to, pid), (pid, to)) if _of_one(conn, a, b)] if role == "partner" else []}


@_whole
def start(conn, who: int, parents=(), siblings=()) -> dict:
    """Save what suggest_start() proposed, or the part of it that the user ticked."""
    n = _begin(conn)
    _name(conn, who)
    _set_meta(conn, "family_me", who)
    parents = list(dict.fromkeys(parents))
    for p in parents:
        _as_parent(conn, p, who)
    if len(parents) == 2:
        _connect(conn, *parents, "partner")
    for s in dict.fromkeys(siblings):
        _as_sibling(conn, s, who)
    _tidy(conn)
    return {"change": n}


@_whole
def name(conn, pid: int, text: str) -> dict:
    """Another name for somebody in the tree. A question mark with the name of somebody who is there already becomes them."""
    n, text, old = _begin(conn), " ".join(str(text or "").split()), _name(conn, pid)
    if not text or re.search(r"[,;]", text) or UNKNOWN.fullmatch(text):
        raise ValueError("Type one name only. Other names go under People" if re.search(r"[,;]", text) else "Type a name first")
    other = _find(conn, text)
    if other == pid and conn.execute("SELECT 1 FROM person WHERE id=? AND lower(name)<>lower(?)", (pid, text)).fetchone():
        other = None  # their own nickname becomes the name
    if other is not None and other != pid:
        if not _is_unknown(conn, pid):
            raise ValueError(f"There is somebody called {text} already, and that is not {old}")
        if conn.execute("SELECT hidden FROM person WHERE id=?", (other,)).fetchone()["hidden"]:
            raise ValueError("A hidden person has this name. Show them again under People first")
        if any(c == other or c in _above(conn, other) for c in _children(conn, pid)):
            raise ValueError(f"{text} comes from the same family further down, so they can't be here too")
        _replace(conn, pid, other)
        return {"change": n, "id": other}
    before = json.loads(_meta(conn, "family_before"))
    before["names"][str(pid)] = [conn.execute("SELECT name FROM person WHERE id=?", (pid,)).fetchone()["name"], text]
    _set_meta(conn, "family_before", json.dumps(before))
    conn.execute("UPDATE person SET name=? WHERE id=?", (text, pid))
    return {"change": n, "id": pid}


@_whole
def take_off(conn, pid: int) -> dict:
    """Out of the tree. The person and their photos stay. If others hang on them, a question mark keeps the place."""
    n = _begin(conn)
    if pid == me(conn):
        raise ValueError("This is you. Choose somebody else as you first")
    _name(conn, pid)
    kids = _children(conn, pid)
    if kids and not _is_unknown(conn, pid) and (_parents(conn, pid) or len(kids) > 1):
        _move(conn, pid, _make(conn))
    conn.execute("DELETE FROM family WHERE ? IN (a, b)", (pid,))
    _tidy(conn, (pid,))
    return {"change": n}


@_whole
def undo(conn, change: int) -> None:
    """Take back the last change, if it still is the last one."""
    ready(conn)
    _write(conn)
    was = json.loads(_meta(conn, "family_before") or "null")
    if not was or str(change) != _meta(conn, "family_change"):
        raise ValueError("Something else was changed since then")
    now = dict(conn.execute("SELECT id, name FROM person").fetchall())
    for pid, text in {**was["people"], **{str(i): t for i, t in was["new"]}}.items():  # renamed, or another person with an old number
        if now.get(int(pid), text) != was["names"].get(pid, [0, text])[1]:
            raise ValueError("Something else was changed since then")
    for pid, (text, _) in was["names"].items():
        if UNKNOWN.fullmatch(text) and conn.execute("SELECT 1 FROM face WHERE person_id=?", (int(pid),)).fetchone():
            raise ValueError("There are photos of this person now, so the name stays")
        if conn.execute("SELECT 1 FROM person WHERE name=? AND id<>?", (text, int(pid))).fetchone():
            raise ValueError(f"Somebody else is called {shown(text)} now")
        conn.execute("UPDATE person SET name=? WHERE id=?", (text, int(pid)))
    old = {i for i, _ in was["new"]}
    for pid, text in was["new"]:
        if not conn.execute("SELECT 1 FROM person WHERE id=? OR name=?", (pid, text)).fetchone():
            conn.execute("INSERT INTO person(id, name) VALUES (?,?)", (pid, text))
            conn.execute("INSERT OR IGNORE INTO family_new(id) VALUES (?)", (pid,))
            conn.executemany("INSERT OR IGNORE INTO alias(person_id, name) VALUES (?,?)", [(i, n) for i, n in was["also"] if i == pid])
    for r in conn.execute("SELECT id FROM family_new WHERE NOT EXISTS (SELECT 1 FROM face WHERE person_id=family_new.id)").fetchall():
        if r["id"] not in old:
            conn.execute("DELETE FROM person WHERE id=?", (r["id"],))
    conn.execute("DELETE FROM family")
    conn.executemany("INSERT INTO family(a, b, kind) SELECT ?1, ?2, ?3 WHERE EXISTS (SELECT 1 FROM person WHERE id=?1) AND EXISTS (SELECT 1 FROM person WHERE id=?2)",
                     was["links"])
    if was["me"] is None:
        conn.execute("DELETE FROM meta WHERE key='family_me'")
    else:
        _set_meta(conn, "family_me", was["me"])
    conn.execute("DELETE FROM meta WHERE key='family_before'")


def leave(conn, pid: int) -> None:
    """This person is about to be an unnamed group again: an empty place stays in the tree. It does not commit."""
    ready(conn)
    if pid in in_tree(conn):
        empty = _make(conn)
        _move(conn, pid, empty)
        if me(conn) == pid:
            conn.execute("DELETE FROM meta WHERE key='family_me'")
        conn.execute("DELETE FROM meta WHERE key='family_before'")


def moved(conn, src: int, dst: int) -> None:
    """src and dst turned out to be one person: dst takes over the places of src. Part of people.merge_persons(), before src is
    deleted, so it does not commit."""
    ready(conn)
    _write(conn)
    _move(conn, src, dst)
    if _meta(conn, "family_me") == str(src):
        _set_meta(conn, "family_me", dst)
    conn.execute("DELETE FROM meta WHERE key='family_before'")  # an undo would bring back places of somebody who is gone
