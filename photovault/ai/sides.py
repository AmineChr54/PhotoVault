"""Faces seen from the side. To the face model an ear and a cheek look the same on everybody, so these faces are not put into
groups. They are asked about one by one, with the whole photo and who was around at that time.

face.side is the distance between the eyes divided by the distance from the eyes to the mouth: about 1 from the front, less than
.5 from the side. NOT_FOUND: no face was found in the small picture of it, and NULL: not looked at yet."""
import math

from . import learn, paths, people

NOT_FOUND = -1
BATCH = 40  # faces per write, about a second of work
EASY = 3.5  # see waiting(): a large face alone in the photo, or one with somebody known around
MAYBE = .2  # below that it is nobody with a name, see unlike()


def number(points) -> float:
    """From the five points of a face: eyes, nose, corners of the mouth."""
    import numpy as np
    p = np.asarray(points, np.float64)
    return round(float(np.linalg.norm(p[1] - p[0]) / (np.linalg.norm((p[3] + p[4] - p[0] - p[1]) / 2) + 1e-6)), 3)


def look(faces, rgb) -> float:
    """The number for a stored face crop. The crop is tight and the detector wants some space around a face, so it gets a frame."""
    import numpy as np
    h, w = rgb.shape[:2]
    m = max(h, w) // 2
    big = np.full((h + 2 * m, w + 2 * m, 3), 114, np.uint8)
    big[m:m + h, m:m + w] = rgb
    want, best = (m + w / 6, m + h / 6, m + w * 5 / 6, m + h * 5 / 6), (.3, None)  # the face is in the middle, see save_face_crop()
    for size in (160, 320):  # the small one is enough for most and four times as fast
        faces.DET = size
        for box, _, points in faces.detect(big):
            x = max(0, min(box[2], want[2]) - max(box[0], want[0])) * max(0, min(box[3], want[3]) - max(box[1], want[1]))
            both = x / ((box[2] - box[0]) * (box[3] - box[1]) + (want[2] - want[0]) * (want[3] - want[1]) - x)
            if both > best[0]:
                best = (both, points)
        if best[1] is not None:
            return number(best[1])
    return NOT_FOUND


def fill(conn, cancel=None, faces=None, limit=None, tell=None) -> int:
    """Look at every face that has no number yet, in its stored crop: those in groups first, then the other unnamed ones. Can be
    stopped at any time (cancel: an Event) and goes on where it was. Nothing is locked while it looks. Those from the side then leave
    their groups. Returns how many it did."""
    import numpy as np
    from PIL import Image
    todo = conn.execute("SELECT id, hash FROM face WHERE side IS NULL AND rejected=0 AND marked<2 "
                        "ORDER BY person_id IS NOT NULL, COALESCE(cluster, -1)<0, manual DESC, id DESC LIMIT ?", (-1 if limit is None else limit,)).fetchall()
    done, out = 0, []

    def save():
        nonlocal done
        with conn:  # a number can belong to another face by now
            conn.executemany("UPDATE face SET side=? WHERE id=? AND hash=? AND side IS NULL", out)
        done += len(out)
        out.clear()
        if tell:
            tell(done, len(todo))
    for i, photo in todo:
        if cancel is not None and cancel.is_set():
            break
        try:
            with Image.open(paths.FACE_CROPS / f"{i}.jpg") as im:
                rgb = np.asarray(im.convert("RGB"))
        except OSError:  # no crop, or a broken one
            continue
        if faces is None:  # 2 threads: it runs in the background for minutes
            from .models import Faces
            faces = Faces(False, det_thresh=.15, threads=2)
        out.append((look(faces, rgb), i, photo))
        if len(out) >= BATCH:
            save()
    if out:
        save()
    people.sides_out(conn)
    if done >= 500:  # how sure is sure enough was found out without this: People learns it again the next time it is open
        with conn:
            conn.execute("DELETE FROM meta WHERE key='learned'")
    return done


# ---------- asking ----------
# Not those who are in a group, or about whom there is a yes or no question
OPEN = (f"FROM face f LEFT JOIN photo p ON p.hash=f.hash WHERE f.person_id IS NULL AND f.rejected=0 AND f.marked<2 AND f.{people.FROM_SIDE} AND COALESCE(f.cluster, -1)<0 "
        f"AND f.id NOT IN ({people.LATER}) AND NOT EXISTS (SELECT 1 FROM question q WHERE q.face_id=f.id AND NOT EXISTS "
        "(SELECT 1 FROM not_person n WHERE n.face_id=q.face_id AND n.person_id=q.person_id))")


def waiting(conn, have=None, limit=None) -> list:
    """Faces from the side without a name, in the order of learn.by_moment(). First the days where an answer is easy and worth it: a large
    face, few people in the photo, somebody known close by. have: the paths the library still has; without its photo nobody is asked."""
    learn.ready(conn)
    rows = conn.execute("SELECT f.id, f.hash, f.x1, (f.y2-f.y1)*MAX(COALESCE(p.height, 0), COALESCE(p.width, 0)) AS px, "
                        f"(SELECT COUNT(*) FROM face o WHERE o.hash=f.hash AND o.rejected=0) AS n {OPEN}").fetchall()
    if have is not None:
        there = learn.with_photo(conn, have)
        rows = [r for r in rows if r["hash"] in there]
    near = learn.around(conn, {r["hash"] for r in rows})

    def worth(r):
        close = near.get(r["hash"], {}).values()
        return min(math.log2(max(r["px"] or 0, 20) / 20), 4) - math.log2(r["n"]) + 2 * any(h for h, _ in close) + bool(close)
    ordered = learn.by_moment(conn, rows, worth, EASY)
    return [r["id"] for r in (learn.first(ordered, limit) if limit else ordered)]


def unlike(conn, have=None) -> tuple:
    """(faces waiting that look like nobody with a name, how many others wait). Takes some seconds."""
    from . import sure
    ids, w, how = waiting(conn, have), sure.World(conn), learn.state(conn)
    how = how if how.get("version") == sure.VERSION else sure.study(w)
    if not how:
        raise ValueError("Name a few more people first")
    face, who, p = sure.judge(w, how)
    known = {int(w.ids[k]) for k, q, s in zip(face, who, p) if int(q) in w.someone and s >= MAYBE}
    return [i for i in ids if i not in known], sum(i in known for i in ids)


def questions(conn, have=None, limit=40) -> list:
    """Who is this? [{"face", "else": the most likely people}], see waiting(). A few more than limit, if
    the last photo has more."""
    ids = waiting(conn, have, limit)
    likely = learn._others(conn, dict.fromkeys(ids), 5)
    return [{"face": i, "else": likely.get(i, [])} for i in ids]
