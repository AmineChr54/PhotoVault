"""People: cluster unnamed faces, name clusters, assign known people. SQL-only helpers are numpy-free
(used by the GUI); clustering functions import numpy/sklearn lazily (worker venv)."""
import re

from . import store

ASSIGN_THRESHOLD = 0.42   # cosine similarity needed to auto-assign a face to a named person
STOP = {"and", "with", "und", "et", "mit", "avec", "&", ","}


# ---------- SQL only ----------
def find_person(conn, name: str) -> int | None:
    """Who has this name, or this other name. Raises ValueError if it is the other name of several people. Other names of
    hidden people don't count, otherwise somebody else's photos would be hidden too."""
    name = name.strip()
    row = conn.execute("SELECT id FROM person WHERE lower(name)=lower(?)", (name,)).fetchone()
    if row:
        return row["id"]
    also = {r["person_id"] for r in conn.execute(
        "SELECT a.person_id, a.name FROM alias a JOIN person p ON p.id=a.person_id WHERE p.hidden=0") if r["name"].casefold() == name.casefold()}
    if len(also) > 1:
        raise ValueError(f"Several people are called {name}. Type the full name")
    return next(iter(also), None)


def person_id(conn, name: str) -> int:
    found = find_person(conn, name)
    return conn.execute("INSERT INTO person(name) VALUES (?)", (name.strip(),)).lastrowid if found is None else found


def also_called(conn, pid: int) -> list:
    return [r["name"] for r in conn.execute("SELECT name FROM alias WHERE person_id=? ORDER BY rowid", (pid,))]


def set_also_called(conn, pid: int, names) -> None:
    """Other names of a person, such as nicknames. Two people can share one, a search then finds both."""
    main, new = conn.execute("SELECT name FROM person WHERE id=?", (pid,)).fetchone()["name"], {}
    for n in names:
        n = " ".join(re.sub(r"[,;]", " ", str(n)).split())  # the page lists them with commas
        if n and n.casefold() != main.casefold():
            new.setdefault(n.casefold(), n)
    conn.execute("DELETE FROM alias WHERE person_id=?", (pid,))
    conn.executemany("INSERT INTO alias(person_id, name) VALUES (?,?)", [(pid, n) for n in new.values()])
    conn.commit()


def called(conn) -> list:
    """[(what the user may type, person id)] for everyone who is not hidden: names, other names, and the single words of a
    longer name, so a first or last name is enough. Such a word is left out if it is the whole name of somebody."""
    rows = conn.execute("SELECT id, name FROM person WHERE hidden=0").fetchall()
    out = [(r["name"], r["id"]) for r in rows]
    out += [(r["name"], r["id"]) for r in conn.execute(
        "SELECT p.id, a.name FROM alias a JOIN person p ON p.id=a.person_id WHERE p.hidden=0 ORDER BY a.rowid")]
    whole = {n.casefold() for n, _ in out}
    for r in rows:
        words = r["name"].split()
        out += [(w, r["id"]) for w in dict.fromkeys(words) if len(words) > 1 and len(w) > 2 and w.isalpha()
                and w.casefold() not in whole | STOP]
    return out


def name_cluster(conn, cluster: int, name: str) -> int:
    pid = person_id(conn, name)
    n = conn.execute("UPDATE face SET person_id=?, manual=1 WHERE cluster=? AND person_id IS NULL AND rejected=0",
                     (pid, cluster)).rowcount
    conn.commit()
    return n


def reject_face(conn, face_id: int) -> None:
    conn.execute("UPDATE face SET rejected=1, person_id=NULL WHERE id=?", (face_id,))
    conn.commit()


def reject_cluster(conn, cluster: int) -> None:
    conn.execute("UPDATE face SET rejected=1 WHERE cluster=? AND person_id IS NULL", (cluster,))
    conn.commit()


def assign_face(conn, face_id: int, name: str) -> None:
    pid = person_id(conn, name)
    conn.execute("UPDATE face SET person_id=?, manual=1, rejected=0 WHERE id=?", (pid, face_id))
    conn.commit()


def rename_person(conn, pid: int, name: str) -> None:
    conn.execute("UPDATE person SET name=? WHERE id=?", (name.strip(), pid))
    conn.commit()


def merge_persons(conn, src: int, dst: int) -> None:
    """src becomes dst, who from then on also goes by the names of src."""
    gone = conn.execute("SELECT name, hidden FROM person WHERE id=?", (src,)).fetchone()
    names = also_called(conn, dst) + ([gone["name"]] if gone and not gone["hidden"] else []) + also_called(conn, src)
    conn.execute("UPDATE face SET person_id=? WHERE person_id=?", (dst, src))
    conn.execute("DELETE FROM person WHERE id=?", (src,))
    set_also_called(conn, dst, names)


def clusters(conn, limit=60, min_size=2):
    """Unnamed clusters, biggest first, each with its best sample faces."""
    rows = conn.execute("SELECT cluster, COUNT(*) n FROM face WHERE cluster>=0 AND person_id IS NULL AND rejected=0 "
                        "GROUP BY cluster HAVING n>=? ORDER BY n DESC LIMIT ?", (min_size, limit)).fetchall()
    out = []
    for r in rows:
        faces = conn.execute("SELECT id FROM face WHERE cluster=? AND person_id IS NULL AND rejected=0 "
                             "ORDER BY score DESC LIMIT 8", (r["cluster"],)).fetchall()
        out.append({"cluster": r["cluster"], "size": r["n"], "faces": [f["id"] for f in faces]})
    return out


def persons(conn, hidden=False):
    return [dict(r) for r in conn.execute(
        "SELECT p.id, p.name, COUNT(f.id) faces, COUNT(DISTINCT f.hash) photos FROM person p "
        "LEFT JOIN face f ON f.person_id=p.id AND f.rejected=0 WHERE p.hidden=? GROUP BY p.id ORDER BY photos DESC",
        (int(hidden),))]


def hide_cluster(conn, cluster: int) -> int:
    """Hide the person behind an unnamed group. They are kept as a hidden person (not just dropped), so a later
    scan recognises new faces of them and those stay hidden too. Returns the person id."""
    n = conn.execute("SELECT COALESCE(MAX(id),0)+1 FROM person").fetchone()[0]
    while conn.execute("SELECT 1 FROM person WHERE name=?", (f"Hidden {n}",)).fetchone():
        n += 1
    pid = conn.execute("INSERT INTO person(name, hidden) VALUES (?,1)", (f"Hidden {n}",)).lastrowid
    conn.execute("UPDATE face SET person_id=?, manual=1 WHERE cluster=? AND person_id IS NULL AND rejected=0", (pid, cluster))
    conn.commit()
    return pid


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


def in_photo(conn, path: str) -> list:
    """The named people in one photo, without hidden ones."""
    return [dict(r) for r in conn.execute(
        "SELECT DISTINCT p.id, p.name FROM seen s JOIN face f ON f.hash=s.hash JOIN person p ON p.id=f.person_id "
        "WHERE s.path=? AND f.rejected=0 AND p.hidden=0 ORDER BY p.name", (path,))]


def person_faces(conn, pid: int, limit=8):
    return [r["id"] for r in conn.execute(
        "SELECT id FROM face WHERE person_id=? AND rejected=0 ORDER BY manual DESC, score DESC LIMIT ?", (pid, limit))]


def parse_query(conn, query: str):
    """Split 'Mom and Nils at the beach' into (['Mom','Nils'], 'at the beach')."""
    main = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM person WHERE hidden=0")}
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
    import numpy as np
    rows = conn.execute(f"SELECT id, emb FROM face WHERE rejected=0 AND {where}").fetchall()
    if not rows:
        return [], np.zeros((0, 512), np.float32)
    return [r["id"] for r in rows], np.stack([store.blob_to_vec(r["emb"], np.float32) for r in rows])


def recluster(conn, min_cluster_size=4):
    """Cluster all unnamed faces with HDBSCAN. Named faces are untouched, so names survive re-runs."""
    import numpy as np
    from sklearn.cluster import HDBSCAN
    ids, x = _load_faces(conn, "person_id IS NULL")
    if len(ids) < min_cluster_size:
        return 0
    x = x / (np.linalg.norm(x, axis=1, keepdims=True) + 1e-9)
    # Search trees don't help in 512 dimensions: comparing all pairs takes seconds instead of minutes. It needs about
    # 16 bytes per pair, so very large libraries stay with the tree.
    labels = HDBSCAN(min_cluster_size=min_cluster_size, min_samples=2, metric="euclidean", copy=True,
                     algorithm="brute" if len(ids) <= 25_000 else "auto").fit_predict(x)
    base = (conn.execute("SELECT COALESCE(MAX(cluster),0) FROM face").fetchone()[0] or 0) + 1
    conn.executemany("UPDATE face SET cluster=? WHERE id=?",
                     [(int(l) + base if l >= 0 else -1, int(i)) for i, l in zip(ids, labels)])
    conn.commit()
    return int(labels.max()) + 1 if labels.size else 0


def assign_known(conn, threshold=ASSIGN_THRESHOLD):
    """Give unnamed faces to the closest named person (cosine >= threshold, vote of the 5 nearest named faces)."""
    import numpy as np
    kn_ids, kn = _load_faces(conn, "person_id IS NOT NULL")
    if not kn_ids:
        return 0
    owner = {r["id"]: r["person_id"] for r in conn.execute(
        "SELECT id, person_id FROM face WHERE person_id IS NOT NULL AND rejected=0")}
    owners = np.array([owner[i] for i in kn_ids])
    un_ids, un = _load_faces(conn, "person_id IS NULL")
    if not un_ids:
        return 0
    sims = un @ kn.T
    changed = []
    for row, fid in zip(sims, un_ids):
        top = np.argsort(-row)[:5]
        votes = {}
        for t in top:
            if row[t] >= threshold:
                votes[int(owners[t])] = votes.get(int(owners[t]), 0) + float(row[t])
        if votes:
            changed.append((max(votes, key=votes.get), int(fid)))
    conn.executemany("UPDATE face SET person_id=?, manual=0 WHERE id=?", changed)
    conn.commit()
    return len(changed)
