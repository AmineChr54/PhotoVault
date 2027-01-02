"""People: cluster unnamed faces, name clusters, assign known people. SQL-only helpers are numpy-free
(used by the GUI); clustering functions import numpy/sklearn lazily (worker venv)."""
import functools
import heapq
import re

from . import store

GROUP_THRESHOLD = 0.45    # groups of unnamed faces are joined if they are at least this alike on average
ASSIGN_THRESHOLD = 0.42   # cosine similarity needed to auto-assign a face to a named person
FROM_SIDE = "side<.5"  # a face seen from the side, or NO_CLUE. NULL: not looked at yet. See sides.py
NO_CLUE = "side=-1"  # no eyes, nose and mouth to be found: looks like anybody
STOP = {"and", "with", "und", "et", "mit", "avec", "&", ","}


# ---------- SQL only ----------

# What the user can say about a group instead of a name. Each group stays apart and is not asked about again.
LABELS = {"stranger": "Stranger",  # somebody they don't know
          "nobody": "No person",  # no real person, or a mix of many
          "unclear": "Can't tell"}  # the picture does not show who it is
NO_FACE = ("nobody", "unclear")  # nothing to recognise anybody by
# The same, typed as a name
SAID = {"nobody": ("not a real person", "no person", "not a person", "no real person", "nobody", "blurry"),
        "unclear": ("i dont know from the picture", "cant tell", "i cant tell", "unclear"),
        "stranger": ("i dont know", "i dont know them", "i dont know this person", "dont know", "idk", "unknown", "stranger")}
EMPTY = r"\? \d+"  # the name of an empty place in the family tree
FORGOT = {"forgot", "forgotten", "i forgot", "forgot name"}


def _whole(fn):
    """All of it or nothing: an error takes back what was written and lets the others write again."""
    @functools.wraps(fn)
    def run(conn, *args, **kw):
        with conn:
            return fn(conn, *args, **kw)
    return run


def find_person(conn, name: str) -> int | None:
    """Who has this name, or this other name. Raises ValueError if it is the other name of several people. Other names of
    hidden people don't count, otherwise somebody else's photos would be hidden too."""
    name = name.strip()
    row = conn.execute("SELECT id FROM person WHERE lower(name)=lower(?)", (name,)).fetchone()
    if row:
        return row["id"]
    also = {r["person_id"] for r in conn.execute(
        "SELECT a.person_id, a.name FROM alias a JOIN person p ON p.id=a.person_id WHERE p.hidden=0 AND p.kind=''") if r["name"].casefold() == name.casefold()}
    if len(also) > 1:
        raise ValueError(f"Several people are called {name}. Type the full name")
    return next(iter(also), None)


def person_id(conn, name: str) -> int:
    found = find_person(conn, name)
    return conn.execute("INSERT INTO person(name) VALUES (?)", (name.strip(),)).lastrowid if found is None else found


def split_names(text: str) -> list:
    """What was typed for one person: the name, then other names, separated by commas."""
    return [" ".join(n.split()) for n in re.split(r"[,;]", str(text)) if n.strip()]


def read_name(conn, text: str, pid=None) -> list:
    """split_names(), and "Jed (my nephew)" is Jed, also called my nephew. But if there is a Jed already, the brackets tell the
    two apart and stay, unless it is the same Jed with the same words. pid: whose new name it is."""
    names = split_names(text)
    if names and re.fullmatch(EMPTY, names[0]):  # an empty place in the family tree is called that
        return []
    m = names and re.fullmatch(r"(.+?) ?\((.+)\)", names[0])
    if m and not conn.execute("SELECT 1 FROM person WHERE lower(name)=lower(?) AND id IS NOT ?", (names[0], pid)).fetchone():
        name, note = m[1].casefold(), m[2].strip()
        others = {r["id"] for r in conn.execute("SELECT id, name FROM person UNION ALL SELECT person_id, name FROM alias") if r["name"].casefold() == name} - {pid}
        if not others or len(others) == 1 and note.casefold() in {n.casefold() for n in also_called(conn, *others)}:
            names[:1] = [m[1], note]
    return names


def _typed(conn, text: str) -> int:
    """The person meant by what was typed for a group. "Forgot" is no name: everyone whose name was forgotten stays their own
    person, as Forgot 1, Forgot 2 and so on. Part of a larger change, so it does not commit."""
    names = read_name(conn, text)
    if not names:
        raise ValueError("Type a name first")
    said = re.sub(r"[^a-z ]", "", names[0].casefold())
    for kind, words in SAID.items():
        if said in words and find_person(conn, names[0]) is None:
            pid = _labelled(conn, kind)
            conn.executemany("INSERT OR IGNORE INTO alias(person_id, name) VALUES (?,?)", [(pid, n) for n in names[1:]])  # a note
            return pid
    if names[0].casefold() in FORGOT:
        have, n = {r["name"].casefold() for r in conn.execute("SELECT name FROM person")}, 1
        while f"forgot {n}" in have:
            n += 1
        names[0] = f"Forgot {n}"
    pid = person_id(conn, names[0])
    known = {n.casefold() for n in also_called(conn, pid)} | {conn.execute("SELECT name FROM person WHERE id=?", (pid,)).fetchone()["name"].casefold()}
    for n in names[1:]:
        if n.casefold() not in known:
            known.add(n.casefold())
            conn.execute("INSERT INTO alias(person_id, name) VALUES (?,?)", (pid, n))
    return pid


def also_called(conn, pid: int) -> list:
    return [r["name"] for r in conn.execute("SELECT name FROM alias WHERE person_id=? ORDER BY rowid", (pid,))]


@_whole
def set_also_called(conn, pid: int, names) -> None:
    _set_also(conn, pid, names)


def _set_also(conn, pid: int, names) -> None:
    """Other names of a person, such as nicknames. Two people can share one, a search then finds both."""
    main, new = conn.execute("SELECT name FROM person WHERE id=?", (pid,)).fetchone()["name"], {}
    for n in names:
        n = " ".join(re.sub(r"[,;]", " ", str(n)).split())  # the page lists them with commas
        if n and n.casefold() != main.casefold():
            new.setdefault(n.casefold(), n)
    conn.execute("DELETE FROM alias WHERE person_id=?", (pid,))
    conn.executemany("INSERT INTO alias(person_id, name) VALUES (?,?)", [(pid, n) for n in new.values()])


def called(conn) -> list:
    """[(what the user may type, person id)] for everyone who is not hidden: names, other names, and the single words of a
    longer name, so a first or last name is enough. Such a word is left out if it is the whole name of somebody."""
    rows = conn.execute("SELECT id, name FROM person WHERE hidden=0 AND kind='' AND NOT (name GLOB '[?] [0-9]*' AND NOT EXISTS "
                        "(SELECT 1 FROM face WHERE person_id=person.id))").fetchall()
    out = [(r["name"], r["id"]) for r in rows]
    out += [(r["name"], r["id"]) for r in conn.execute(
        "SELECT p.id, a.name FROM alias a JOIN person p ON p.id=a.person_id WHERE p.hidden=0 AND p.kind='' ORDER BY a.rowid")]
    whole = {n.casefold() for n, _ in out}
    for r in rows:
        words = r["name"].split()
        out += [(w, r["id"]) for w in dict.fromkeys(words) if len(words) > 1 and len(w) > 2 and w.isalpha()
                and w.casefold() not in whole | STOP]
    return out


def _write(conn) -> None:
    """From here on nobody else writes, so what is read now is still true when it is changed."""
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")


def _new_groups(conn, count=1) -> int:
    """The first of `count` group numbers that never were in use: a page that is still open must not mean another group."""
    _write(conn)
    used = conn.execute("SELECT MAX(COALESCE((SELECT MAX(cluster) FROM face),0), "
                        "COALESCE((SELECT CAST(value AS INTEGER) FROM meta WHERE key='last_group'),0))").fetchone()[0]
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('last_group', ?)", (str(used + count),))
    return used + 1


def _unnamed(conn, cluster) -> list:
    _write(conn)
    ids = [r["id"] for r in conn.execute("SELECT id FROM face WHERE cluster=? AND person_id IS NULL AND rejected=0", (cluster,))]
    if not ids:
        raise ValueError("The groups have changed. Open People again")
    return ids


@_whole
def name_group(conn, cluster: int, name: str, without=()) -> tuple:
    """(person id, faces). name: see _typed(). without: ids of faces that are somebody else, they become an unnamed group of
    their own."""
    without = {int(i) for i in without}
    ids = _unnamed(conn, cluster)
    if without.issuperset(ids):
        raise ValueError("Every face is taken out, so there is nobody to name")
    pid, rest = _typed(conn, name), _new_groups(conn) if without & set(ids) else None  # an old page must not mean the rest
    for i in ids:
        if i in without:
            conn.execute("UPDATE face SET cluster=? WHERE id=?", (rest, i))
            conn.execute("INSERT OR IGNORE INTO not_person(face_id, person_id) VALUES (?,?)", (i, pid))
        else:
            conn.execute("DELETE FROM not_person WHERE face_id=? AND person_id=?", (i, pid))
            conn.execute("UPDATE face SET person_id=?, manual=1 WHERE id=?", (pid, i))
    n = len(set(ids) - without)
    conn.commit()
    return pid, n


def name_cluster(conn, cluster: int, name: str, without=()) -> int:
    return name_group(conn, cluster, name, without)[1]


@_whole
def reject_face(conn, face_id: int) -> None:
    conn.execute("UPDATE face SET rejected=1, person_id=NULL WHERE id=?", (face_id,))
    conn.commit()


@_whole
def reject_cluster(conn, cluster: int) -> int:
    return conn.execute("UPDATE face SET rejected=1 WHERE cluster=? AND person_id IS NULL", (cluster,)).rowcount


@_whole
def assign_face(conn, face_id: int, name: str) -> None:
    pid = person_id(conn, name)
    conn.execute("UPDATE face SET person_id=?, manual=1, rejected=0 WHERE id=?", (pid, face_id))
    conn.execute("DELETE FROM not_person WHERE face_id=? AND person_id=?", (face_id, pid))
    conn.commit()


@_whole
def rename_person(conn, pid: int, name: str) -> None:
    conn.execute("UPDATE person SET name=?, kind='' WHERE id=?", (name.strip(), pid))
    conn.commit()


@_whole
def merge_persons(conn, src: int, dst: int) -> None:
    """src becomes dst, who from then on also goes by the names of src and has their place in the family tree."""
    from . import family  # it needs this module itself
    family.moved(conn, src, dst)
    take_over(conn, src, dst)


def take_over(conn, src: int, dst: int) -> None:
    """The part of merge_persons() without the family tree. It does not commit."""
    from . import circles
    circles.moved(conn, src, dst)
    gone = conn.execute("SELECT name, hidden, kind FROM person WHERE id=?", (src,)).fetchone()
    real = gone and not gone["hidden"] and not gone["kind"] and not re.fullmatch(r"(Forgot|\?) \d+", gone["name"])
    names = also_called(conn, dst) + ([gone["name"]] if real else []) + also_called(conn, src)
    conn.execute("UPDATE face SET person_id=? WHERE person_id=?", (dst, src))
    conn.execute("UPDATE OR IGNORE not_person SET person_id=? WHERE person_id=?", (dst, src))
    conn.execute("DELETE FROM not_person WHERE person_id=? AND face_id IN (SELECT id FROM face WHERE person_id=?)", (dst, dst))
    conn.execute("DELETE FROM person WHERE id=?", (src,))
    _set_also(conn, dst, names)


def cluster_faces(conn, cluster: int, limit=300) -> list:
    return [r["id"] for r in conn.execute("SELECT id FROM face WHERE cluster=? AND person_id IS NULL AND rejected=0 "
                                          "ORDER BY score DESC LIMIT ?", (cluster, limit))]


@_whole
def take_out(conn, pid: int, faces) -> int:
    """These faces are not this person. They become an unnamed group of their own."""
    new, n = _new_groups(conn), 0
    for i in faces:
        if conn.execute("UPDATE face SET person_id=NULL, manual=0, cluster=? WHERE id=? AND person_id=?", (new, int(i), pid)).rowcount:
            conn.execute("INSERT OR IGNORE INTO not_person(face_id, person_id) VALUES (?,?)", (int(i), pid))
            n += 1
    conn.commit()
    return n


@_whole
def move(conn, pid: int, faces, name="", kind="") -> dict:
    """These faces of pid are somebody else: whoever has this name, or one of LABELS. Without either they are asked about as an
    unnamed group. Returns {"faces", "person", "name"}."""
    _write(conn)
    faces = [int(i) for i in faces if conn.execute("SELECT 1 FROM face WHERE id=? AND person_id=? AND rejected=0", (int(i), pid)).fetchone()]
    if not faces:
        raise ValueError("The faces have changed. Open the person again")
    to = _labelled(conn, kind) if kind else _typed(conn, name) if str(name or "").strip() else None
    if to == pid:
        raise ValueError("That is the same person")
    new = _new_groups(conn)
    for i in faces:
        conn.execute("INSERT OR IGNORE INTO not_person(face_id, person_id) VALUES (?,?)", (i, pid))
        if to is None:
            conn.execute("UPDATE face SET person_id=NULL, manual=0, cluster=? WHERE id=?", (new, i))
        else:
            conn.execute("DELETE FROM not_person WHERE face_id=? AND person_id=?", (i, to))
            conn.execute("UPDATE face SET person_id=?, manual=1 WHERE id=?", (to, i))
    leave_if_empty(conn, pid)
    who = to and conn.execute("SELECT name FROM person WHERE id=?", (to,)).fetchone()["name"]
    return {"faces": len(faces), "person": to, "name": who}


def leave_if_empty(conn, pid: int) -> None:
    """An empty "Forgot 3" is nobody any more. Part of a larger change, so it does not commit."""
    from . import family
    was = conn.execute("SELECT * FROM person WHERE id=?", (pid,)).fetchone()
    if not real_name(was) and not conn.execute("SELECT 1 FROM face WHERE person_id=?", (pid,)).fetchone():
        family.leave(conn, pid)
        conn.execute("DELETE FROM person WHERE id=?", (pid,))


def real_name(p) -> bool:
    return not p["kind"] and not re.fullmatch(rf"(Hidden|Forgot) \d+|{EMPTY}", p["name"])


SHOWN = ("cluster>=0 AND person_id IS NULL AND rejected=0 GROUP BY cluster "  # small ones only if the user took them out
         "HAVING (COUNT(*)>=? OR MAX(id IN (SELECT face_id FROM not_person)))")
LATER = "SELECT face_id FROM ask_later WHERE until>CAST(strftime('%s','now') AS INTEGER)"
LATER_DAYS = 30
NEVER = 2 ** 40  # "until" of a face nobody is asked about any more, unless it looks like somebody with a name one day


def _asked(later) -> str:
    """SHOWN, and if later is True or False only those the user wants to be asked about later, or only the others."""
    return SHOWN if later is None else f"{SHOWN} AND (AVG(id IN ({LATER}))>=.5)={int(later)}"


def count_clusters(conn, min_size=2, later=None) -> int:
    return conn.execute(f"SELECT COUNT(*) FROM (SELECT 1 FROM face WHERE {_asked(later)})", (min_size,)).fetchone()[0]


def clusters(conn, limit=60, min_size=2, later=None):
    """Unnamed clusters, biggest first, each with its best sample faces. later: see _asked()."""
    rows = conn.execute(f"SELECT cluster, COUNT(*) n FROM face WHERE {_asked(later)} "
                        "ORDER BY MAX(id IN (SELECT face_id FROM not_person)) DESC, n DESC LIMIT ?", (min_size, limit)).fetchall()
    out = []
    for r in rows:
        faces = conn.execute("SELECT id FROM face WHERE cluster=? AND person_id IS NULL AND rejected=0 "
                             "ORDER BY score DESC LIMIT 8", (r["cluster"],)).fetchall()
        out.append({"cluster": r["cluster"], "size": r["n"], "faces": [f["id"] for f in faces]})
    return out


def persons(conn, hidden=False, kind=""):
    """Everyone with a name, or those with one of the LABELS, or the hidden ones. "? 1" is an empty place in the family tree.
    A label without faces is left out: they all belong to somebody else by now."""
    return [dict(r) for r in conn.execute(
        "SELECT p.id, p.name, COUNT(f.id) faces, COUNT(DISTINCT f.hash) photos FROM person p "
        "LEFT JOIN face f ON f.person_id=p.id AND f.rejected=0 WHERE p.hidden=? AND (p.hidden=1 OR p.kind=?) GROUP BY p.id HAVING photos>0 OR p.kind='' AND p.name NOT GLOB '[?] [0-9]*' ORDER BY photos DESC",
        (int(hidden), kind))]


def _labelled(conn, kind: str) -> int:
    if kind not in LABELS:
        raise ValueError("Unknown label")
    have, n = {r["name"] for r in conn.execute("SELECT name FROM person")}, 1
    while f"{LABELS[kind]} {n}" in have:
        n += 1
    return conn.execute("INSERT INTO person(name, kind) VALUES (?,?)", (f"{LABELS[kind]} {n}", kind)).lastrowid


@_whole
def label_group(conn, cluster: int, kind: str) -> int:
    """Instead of a name, one of LABELS. Returns the person id."""
    _unnamed(conn, cluster)
    pid = _labelled(conn, kind)
    conn.execute("UPDATE face SET person_id=?, manual=1 WHERE cluster=? AND person_id IS NULL AND rejected=0", (pid, cluster))
    return pid


@_whole
def ask_later(conn, cluster=None, face=None, on=True) -> None:
    """Nobody is asked about this unnamed group, or this face, for LATER_DAYS days. on=False: ask now."""
    ids = _unnamed(conn, cluster) if cluster is not None else [int(face)]
    _write(conn)
    if on:
        conn.executemany("INSERT OR REPLACE INTO ask_later(face_id, until) SELECT id, CAST(strftime('%s','now') AS INTEGER)+? FROM face WHERE id=?",
                         [(LATER_DAYS * 86400, i) for i in ids])
    else:
        conn.executemany("DELETE FROM ask_later WHERE face_id=?", [(i,) for i in ids])


@_whole
def ask_never(conn, faces) -> int:
    """Nobody is asked any more who these unnamed faces are. Nothing is said about them: should one look like somebody who gets a name
    later, "Is this them?" still comes. Returns how many it were."""
    _write(conn)
    return sum(conn.execute("INSERT OR REPLACE INTO ask_later(face_id, until) SELECT id, ? FROM face WHERE id=? AND person_id IS NULL AND rejected=0",
                            (NEVER, int(i))).rowcount for i in faces)


@_whole
def strangers(conn, faces) -> int:
    """The user knows none of these faces in a photo. Those that have a name by hand since then are left alone. Returns how many it were."""
    n = 0
    for i in dict.fromkeys(map(int, faces)):
        if conn.execute("SELECT 1 FROM face WHERE id=? AND rejected=0 AND NOT (manual=1 AND person_id IS NOT NULL)", (i,)).fetchone():
            this_is(conn, i, kind="stranger")
            n += 1
    return n


@_whole
def split_group(conn, cluster: int, faces) -> int:
    """These faces of an unnamed group are another person. They become a group of their own. Returns its number."""
    ids, out = _unnamed(conn, cluster), {int(i) for i in faces}
    out &= set(ids)
    if not out:
        raise ValueError("Choose the faces first")
    if out == set(ids):
        raise ValueError("These are all of them. Leave somebody in the group")
    new = _new_groups(conn)
    conn.executemany("UPDATE face SET cluster=? WHERE id=?", [(new, i) for i in out])
    n = conn.execute("SELECT COALESCE(MAX(split), 0)+1 FROM apart").fetchone()[0]  # remembered for the next time they are grouped
    conn.executemany("INSERT INTO apart(face_id, split, side) VALUES (?,?,?)", [(i, n, int(i in out)) for i in ids])
    # shown next to each other, also if they are small now. Nobody has number 0
    conn.executemany("INSERT OR IGNORE INTO not_person(face_id, person_id) VALUES (?,0)", [(i,) for i in [*sorted(out)[:4], *sorted(set(ids) - out)[:4]]])
    return new


@_whole
def ask_again(conn, who) -> dict:
    """who: [(id, name the page showed)] of people without a real name. They are unnamed groups again, one for each, and the page
    asks who they are. Somebody hidden who has a name is only shown again. Returns {"asked", "shown"}."""
    from . import family
    _write(conn)
    out = {"asked": 0, "shown": 0}
    for pid, name in who:
        p = conn.execute("SELECT name, hidden, kind FROM person WHERE id=?", (int(pid),)).fetchone()
        empty = p and (p["kind"] or re.fullmatch(r"(Hidden|Forgot) \d+", p["name"]))
        if not p or p["name"] != name or not (empty or p["hidden"]):  # an old page: this may be somebody else by now
            raise ValueError("People have changed. Open People again")
        if not empty:
            conn.execute("UPDATE person SET hidden=0 WHERE id=?", (int(pid),))
            out["shown"] += 1
            continue
        family.leave(conn, int(pid))
        new = _new_groups(conn)
        ids = [r["id"] for r in conn.execute("SELECT id FROM face WHERE person_id=?", (int(pid),))]
        conn.executemany("UPDATE face SET person_id=NULL, manual=0, cluster=? WHERE id=?", [(new, i) for i in ids])
        if len(ids) < 4:  # too small to be asked about, except for what the user has touched (see SHOWN). Nobody has number 0
            conn.executemany("INSERT OR IGNORE INTO not_person(face_id, person_id) VALUES (?,0)", [(i,) for i in ids])
        conn.execute("DELETE FROM person WHERE id=?", (int(pid),))
        out["asked"] += 1
    return out


def _hidden_person(conn) -> int:
    n = conn.execute("SELECT COALESCE(MAX(id),0)+1 FROM person").fetchone()[0]
    while conn.execute("SELECT 1 FROM person WHERE name=?", (f"Hidden {n}",)).fetchone():
        n += 1
    return conn.execute("INSERT INTO person(name, hidden) VALUES (?,1)", (f"Hidden {n}",)).lastrowid


@_whole
def hide_cluster(conn, cluster: int) -> int:
    """Hide the person behind an unnamed group. They are kept as a hidden person (not just dropped), so a later
    scan recognises new faces of them and those stay hidden too. Returns the person id."""
    _unnamed(conn, cluster)
    pid = _hidden_person(conn)
    conn.execute("UPDATE face SET person_id=?, manual=1 WHERE cluster=? AND person_id IS NULL AND rejected=0", (pid, cluster))
    conn.commit()
    return pid


@_whole
def set_hidden(conn, pid: int, hidden: bool) -> None:
    conn.execute("UPDATE person SET hidden=? WHERE id=?", (int(hidden), pid))
    conn.commit()


def person_paths(conn, pid: int) -> list:
    """Paths of every known copy of the photos this person is in."""
    return [r["path"] for r in conn.execute(
        "SELECT DISTINCT s.path FROM face f JOIN seen s ON s.hash=f.hash WHERE f.person_id=? AND f.rejected=0", (pid,))]


def hidden_paths(conn) -> set:
    """Photos with a hidden person in them, so that memories don't bring them up."""
    return {r["path"] for r in conn.execute(
        "SELECT DISTINCT s.path FROM person p JOIN face f ON f.person_id=p.id JOIN seen s ON s.hash=f.hash "
        "WHERE p.hidden=1 AND f.rejected=0")}


def hidden_files(conn) -> frozenset:
    """The same, and also the size and time (marks.KEY) of each of these files, now and before: that stays the same when a file is
    moved, so it is left out at once, also before the AI knows its new path."""
    cur = conn.cursor()
    cur.row_factory = None
    # one list of contents, not a JOIN: Life asks for this each time it opens
    return frozenset(x for r in cur.execute("""WITH h AS MATERIALIZED (SELECT DISTINCT hash FROM face WHERE rejected=0 AND person_id IN (SELECT id FROM person WHERE hidden=1)),
        f AS (SELECT path, size, mtime FROM seen WHERE hash IN h UNION ALL SELECT NULL, size, mtime FROM seen_before WHERE hash IN h
              UNION ALL SELECT NULL, size, mtime FROM photo WHERE hash IN h)
        SELECT path, size || '|' || CAST(mtime * 100 + 0.00005 AS INTEGER) FROM f""") for x in r if x)


def in_photo(conn, path: str) -> list:
    """The named people in one photo, without hidden ones."""
    return [dict(r) for r in conn.execute(
        "SELECT DISTINCT p.id, p.name FROM seen s JOIN face f ON f.hash=s.hash JOIN person p ON p.id=f.person_id "
        "WHERE s.path=? AND f.rejected=0 AND p.hidden=0 AND p.kind='' ORDER BY p.name", (path,))]


def faces_in(conn, path: str) -> list | None:
    """Every face in one photo, from left to right: {id, person, name, hidden, kind, group, marked}, group: the unnamed one it is in, marked: by hand. None if it was not scanned yet. Hidden people
    have no name here."""
    seen = conn.execute("SELECT hash FROM seen WHERE path=?", (path,)).fetchone()
    return seen and [{"id": r["id"], "person": r["person_id"], "name": None if r["hidden"] else r["name"], "hidden": bool(r["hidden"]), "kind": r["kind"] or "",
                      "group": r["cluster"] if r["person_id"] is None and (r["cluster"] if r["cluster"] is not None else -1) >= 0 else None, "marked": r["marked"] > 0}
                     for r in conn.execute("SELECT f.id, f.person_id, f.cluster, f.marked, p.name, p.hidden, p.kind FROM face f LEFT JOIN person p ON p.id=f.person_id "
                                           "WHERE f.hash=? AND f.rejected=0 ORDER BY f.x1, f.id", (seen["hash"],))]


@_whole
def this_is(conn, face_id: int, name=None, kind="") -> dict:
    """Name the person behind one face, or give them one of LABELS, or hide them if there is neither. The rest of an
    unnamed group comes along (not for NO_FACE), and so do faces nobody named by hand that look more like this one than like the person they were given to.
    Returns {"person", "name", "faces": how many, "more": how many of them were found by likeness}."""
    _write(conn)
    face = conn.execute("SELECT * FROM face WHERE id=? AND (rejected=0 OR marked>0)", (face_id,)).fetchone()  # a mark is not shown until it has a name
    if not face:
        raise ValueError("The faces have changed. Open the photo again")
    pid, old = _labelled(conn, kind) if kind else _hidden_person(conn) if name is None else _typed(conn, name), face["person_id"]
    ids = [face_id]
    if old == pid:
        conn.execute("UPDATE face SET manual=1 WHERE id=?", (face_id,))
    else:
        kind = conn.execute("SELECT kind FROM person WHERE id=?", (pid,)).fetchone()["kind"]  # also if it was typed
        if kind not in NO_FACE and old is None and (face["cluster"] if face["cluster"] is not None else -1) >= 0:
            ids += [r["id"] for r in conn.execute("SELECT id FROM face WHERE cluster=? AND person_id IS NULL AND rejected=0 AND id<>? "
                                                  "AND id NOT IN (SELECT face_id FROM not_person WHERE person_id=?)", (face["cluster"], face_id, pid))]
        if old is not None:
            conn.execute("INSERT OR IGNORE INTO not_person(face_id, person_id) VALUES (?,?)", (face_id, old))
        conn.execute("DELETE FROM not_person WHERE face_id=? AND person_id=?", (face_id, pid))
        conn.executemany("UPDATE face SET person_id=?, manual=1, rejected=0 WHERE id=?", [(pid, i) for i in ids])
    more = [] if kind in NO_FACE else _alike(conn, pid, ids)  # a blurry spot is like many others
    conn.executemany("UPDATE face SET person_id=?, manual=0 WHERE id=?", [(pid, i) for i in more])
    who = conn.execute("SELECT name FROM person WHERE id=?", (pid,)).fetchone()["name"]
    return {"person": pid, "name": who, "faces": len(ids) + len(more), "more": len(more)}


def _alike(conn, pid, ids) -> list:
    """Faces that look like these and that nobody named by hand, at most one in a photo. From the side everybody looks like
    everybody, so such a face only brings faces from the front along."""
    try:
        import numpy as np
    except ImportError:
        return []
    def unit(x):
        return x / (np.linalg.norm(x, axis=1, keepdims=True) + 1e-9)
    mine = ",".join(map(str, map(int, ids)))
    known, ref = _load_faces(conn, f"id IN ({mine}) AND {NO_CLUE} IS NOT TRUE")
    if not known:
        return []
    front = conn.execute(f"SELECT 1 FROM face WHERE id IN ({mine}) AND {FROM_SIDE} IS NOT TRUE").fetchone()
    free, x = _load_faces(conn, f"id NOT IN ({mine}) AND (person_id IS NULL OR (manual=0 AND person_id<>{int(pid)})) "
                                f"AND id NOT IN (SELECT face_id FROM not_person WHERE person_id={int(pid)}) AND {NO_CLUE if front else FROM_SIDE} IS NOT TRUE")
    if not free:
        return []
    x, near = unit(x), {}
    sure = (x @ unit(ref).T).max(1)
    info = {r["id"]: r for r in conn.execute("SELECT id, hash, person_id FROM face")}
    taken = {r["hash"] for r in conn.execute("SELECT hash FROM face WHERE person_id=? AND rejected=0", (pid,))}
    for k in np.argsort(-sure):
        if sure[k] < ASSIGN_THRESHOLD:
            break
        r = info[free[k]]
        if r["hash"] in taken:
            continue
        owner = r["person_id"]
        if owner is not None:  # given to somebody by likeness: only if this one is clearly closer than what was named by hand
            if owner not in near:
                near[owner] = unit(_load_faces(conn, f"person_id={owner} AND manual=1")[1])
            if len(near[owner]) and float((near[owner] @ x[k]).max()) + .05 > sure[k]:
                continue
        taken.add(r["hash"])
        near.setdefault(None, []).append(free[k])
    return near.get(None, [])


def person_faces(conn, pid: int, limit=8):
    return [r["id"] for r in conn.execute(
        "SELECT id FROM face WHERE person_id=? AND rejected=0 ORDER BY manual DESC, score DESC LIMIT ?", (pid, limit))]


def parse_query(conn, query: str):
    """Split 'Mom and Nils at the beach' into (['Mom','Nils'], 'at the beach')."""
    main = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM person WHERE hidden=0 AND kind=''")}
    names = {}
    for nm, pid in called(conn):
        names.setdefault(nm.casefold(), (nm, set()))[1].add(pid)
    found = []
    rest = query
    for nm, who in sorted(names.values(), key=lambda x: len(x[0]), reverse=True):
        if len(who) > 1:  # this search can't look for one person or another
            continue
        pat = re.compile(r"(?<!\w)" + re.escape(nm) + r"(?!\w)", re.I)
        if pat.search(rest):
            found += [n for n in (main[p] for p in who) if n not in found]
            rest = pat.sub(" ", rest)
    words = [w for w in re.split(r"\s+", rest) if w and w.lower() not in STOP]
    return found, " ".join(words).strip()


# ---------- numpy / sklearn (worker) ----------
def _load_faces(conn, where):
    """(ids, vectors). The only way to the vectors, for everything that compares faces: a face marked by hand without one is left out here."""
    import numpy as np
    rows = conn.execute(f"SELECT id, emb FROM face WHERE rejected=0 AND marked<2 AND {where}").fetchall()
    if not rows:
        return [], np.zeros((0, 512), np.float32)
    return [r["id"] for r in rows], np.stack([store.blob_to_vec(r["emb"], np.float32) for r in rows])


def _neighbours(x, count=60):
    """(first, second, similarity) for every face and the faces most like it, each pair once."""
    import numpy as np
    n, k = len(x), min(count, len(x) - 1)
    near, sims = np.empty((n, k), np.int64), np.empty((n, k), np.float32)
    step = min(2000, max(50, 40_000_000 // n))  # rows at a time, so that large libraries don't take more memory for this
    for s in range(0, n, step):
        part = x[s:s + step] @ x.T
        part[np.arange(len(part)), np.arange(s, s + len(part))] = -2  # not itself
        near[s:s + step] = np.argpartition(-part, k - 1, axis=1)[:, :k]
        sims[s:s + step] = np.take_along_axis(part, near[s:s + step], axis=1)
    a, b, w = np.repeat(np.arange(n), k), near.ravel(), sims.ravel()
    _, once = np.unique(np.minimum(a, b) * n + np.maximum(a, b), return_index=True)
    return a[once], b[once], w[once]


def group_faces(x, photos, threshold=GROUP_THRESHOLD, apart=None):
    """A label for every face. x: normalised vectors, photos: where each face is from. The most alike are joined first, as long
    as two groups are alike on average, and never two faces of one photo: those are different people. apart: for a face, what it
    must not be together with either: {number of the face: {(split, side)}}, the other side of a split by the user."""
    import numpy as np
    n = len(x)
    label, total, size, inside = list(range(n)), x.astype(np.float64), [1] * n, [{p} for p in photos]
    sides = [set((apart or {}).get(i, ())) for i in range(n)]
    never = [{(s, 1 - k) for s, k in w} for w in sides]
    near, version, queue = [set() for _ in range(n)], [0] * n, []
    for a, b, w in zip(*_neighbours(x)):
        if w >= threshold:
            a, b = int(a), int(b)
            near[a].add(b)
            near[b].add(a)
            queue.append((-float(w), a, b, 0, 0))
    heapq.heapify(queue)
    while queue:
        _, a, b, va, vb = heapq.heappop(queue)
        if version[a] != va or version[b] != vb or inside[a] & inside[b] or never[a] & sides[b]:
            continue
        if len(near[a]) < len(near[b]):
            a, b = b, a
        total[a] += total[b]
        size[a] += size[b]
        inside[a] |= inside[b]
        sides[a] |= sides[b]
        never[a] |= never[b]
        label[b] = a
        version[a] += 1
        version[b] = -1
        for c in near[b]:
            near[c].discard(b)
            if c != a:
                near[a].add(c)
                near[c].add(a)
        near[b] = set()
        others = list(near[a])
        if others:
            alike = total[others] @ total[a] / (np.array([size[c] for c in others]) * size[a])
            for c, w in zip(others, alike):
                if w >= threshold:
                    heapq.heappush(queue, (-float(w), a, c, version[a], version[c]))
    for i in range(n):
        while label[i] != label[label[i]]:
            label[i] = label[label[i]]
    return np.array(label)


@_whole
def sides_out(conn) -> int:
    """Take the faces from the side out of the unnamed groups."""
    return conn.execute(f"UPDATE face SET cluster=-1 WHERE person_id IS NULL AND cluster>=0 AND {FROM_SIDE}").rowcount


@_whole
def recluster(conn, min_cluster_size=4):
    """Group all unnamed faces. Named faces are untouched, so names survive re-runs. Faces from the side are in no group: they look
    like those of other people, and nobody could give such a group one name. sides.py asks about them one by one."""
    import numpy as np
    sides_out(conn)
    ids, x = _load_faces(conn, f"person_id IS NULL AND {FROM_SIDE} IS NOT TRUE")
    if len(ids) < min_cluster_size:
        return 0
    photo = {r["id"]: r["hash"] for r in conn.execute("SELECT id, hash FROM face")}
    x = x / (np.linalg.norm(x, axis=1, keepdims=True) + 1e-9)
    at, apart = {i: k for k, i in enumerate(ids)}, {}
    for r in conn.execute("SELECT face_id, split, side FROM apart"):
        if r["face_id"] in at:
            apart.setdefault(at[r["face_id"]], set()).add((r["split"], r["side"]))
    _, labels, sizes = np.unique(group_faces(x, [photo[i] for i in ids], apart=apart), return_inverse=True, return_counts=True)
    base = _new_groups(conn, len(sizes))
    out = {r["face_id"] for r in conn.execute("SELECT face_id FROM not_person")}
    keep = {int(g) for i, g in zip(ids, labels) if i in out} | set(np.flatnonzero(sizes >= min_cluster_size).tolist())
    conn.executemany("UPDATE face SET cluster=? WHERE id=? AND person_id IS NULL",  # named in the meantime
                     [(int(g) + base if int(g) in keep else -1, int(i)) for i, g in zip(ids, labels)])
    conn.commit()
    return int((sizes >= min_cluster_size).sum())


@_whole
def assign_known(conn, threshold=ASSIGN_THRESHOLD):
    """Give unnamed faces to the closest named person (cosine >= threshold, vote of the 5 nearest named faces)."""
    import numpy as np
    kn_ids, kn = _load_faces(conn, "person_id IN (SELECT id FROM person WHERE kind NOT IN ('nobody','unclear'))")
    if not kn_ids:
        return 0
    owner = {r["id"]: r["person_id"] for r in conn.execute(
        "SELECT id, person_id FROM face WHERE person_id IS NOT NULL AND rejected=0")}
    owners = np.array([owner[i] for i in kn_ids])
    un_ids, un = _load_faces(conn, "person_id IS NULL")
    if not un_ids:
        return 0
    sims = un @ kn.T
    never = {(r["face_id"], r["person_id"]) for r in conn.execute("SELECT face_id, person_id FROM not_person")}
    changed = []
    for row, fid in zip(sims, un_ids):
        top = np.argsort(-row)[:5]
        votes = {}
        for t in top:
            if row[t] >= threshold and (fid, int(owners[t])) not in never:
                votes[int(owners[t])] = votes.get(int(owners[t]), 0) + float(row[t])
        if votes:
            changed.append((max(votes, key=votes.get), int(fid)))
    return sum(conn.execute("UPDATE face SET person_id=?, manual=0 WHERE id=? AND person_id IS NULL AND rejected=0 "  # as above
                            "AND EXISTS (SELECT 1 FROM person WHERE id=?) "
                            "AND NOT EXISTS (SELECT 1 FROM not_person WHERE face_id=face.id AND person_id=?)", (pid, fid, pid, pid)).rowcount for pid, fid in changed)
