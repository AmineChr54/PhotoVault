import http.client
import json
import os

import pytest
from PIL import Image

from photovault.core import config, db, periods, scanner


def photo(path, date=None, color=(90, 120, 200)):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    ex = Image.Exif()
    if date:
        ex.get_ifd(0x8769)[36867] = date
        ex[272] = "Pixel 9"
    Image.new("RGB", (640, 480), color).save(path, "JPEG", exif=ex)


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "APP_DIR", tmp_path / "home")
    monkeypatch.setattr(config, "DB_FILE", tmp_path / "home" / "library.db")
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "home" / "settings.json")
    from photovault.ai import paths as ai_paths
    monkeypatch.setattr(ai_paths, "AI_DB", tmp_path / "home" / "ai" / "ai.db")
    monkeypatch.setattr(ai_paths, "FACE_CROPS", tmp_path / "home" / "ai" / "facecrops")
    from photovault.web import server
    lib = tmp_path / "Library"
    photo(str(lib / "a.jpg"), "2019:07:10 12:00:00")
    photo(str(lib / "b.jpg"), "2019:08:31 23:59:59", (200, 60, 60))
    photo(str(lib / "c.jpg"), "2019:09:01 00:00:00", (60, 200, 60))
    photo(str(lib / "undated.jpg"))
    (tmp_path / "secret.txt").write_text("private")
    s = config.Settings(library_roots=[str(lib)], organized_root=str(lib), quarantine_dir=str(tmp_path / "_Q"),
                        backup_sources=[str(lib)], backup_target=str(tmp_path / "Backup"))
    conn = db.connect()
    for i, p in enumerate(sorted(lib.rglob("*.*"))):
        os.utime(p, (1_600_000_000 + i,) * 2)  # real photos are not all written in the same moment
    scanner.scan(s, conn=conn)
    s.save()
    srv, app, url = server.serve()

    def ask(path, method="GET", body=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=10)
        head = {"Cookie": f"pv={app.token}", **{k.replace("_", "-"): v for k, v in headers.items()}}
        if body is not None:
            head.setdefault("Content-Type", "application/json")
        c.request(method, path, None if body is None else json.dumps(body), head)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, json.loads(data) if r.getheader("Content-Type") == "application/json" and data else data
    yield ask, app, conn, lib
    srv.shutdown()
    srv.server_close()


# ---------- periods ----------
def test_period_contains_its_last_day_and_skips_undated(site):
    _, _, conn, _ = site
    periods.save(conn, "Summer 2019", "2019-07-01", "2019-08-31")
    periods.save(conn, "Since then", "2019-09-01")
    got = {p["name"]: p for p in periods.listing(conn)}
    assert got["Summer 2019"]["count"] == 2 and got["Since then"]["count"] == 1
    assert got["Summer 2019"]["cover"]


@pytest.mark.parametrize("args", [("", "2019-01-01"), ("x", "soon"), ("x", "2019-02-01", "2019-01-01"),
                                  ("x", "2019-01-01", None, "other")])
def test_period_rejects_bad_input(site, args):
    with pytest.raises(ValueError):
        periods.save(site[2], *args)


def test_removing_a_period_keeps_photos(site):
    ask, _, conn, lib = site
    pid = periods.save(conn, "x", "2019-01-01")
    assert ask("/api/remove_period", "POST", {"id": pid})[0].status == 200
    assert periods.listing(conn) == [] and len(os.listdir(lib)) == 4


# ---------- access ----------
def test_server_refuses_strangers(site):
    ask, app, *_ = site
    assert ask("/api/timeline", Cookie="")[0].status == 403
    assert ask("/api/timeline", Cookie="pv=wrong")[0].status == 403
    assert ask("/api/timeline", Host="evil.example")[0].status == 403
    assert ask("/?t=wrong", Cookie="")[0].status == 403
    assert ask("/api/save_period", "POST", {"name": "x"}, Content_Type="text/plain")[0].status == 403
    r, _ = ask(f"/?t={app.token}", Cookie="")
    assert r.status == 303 and "HttpOnly" in r.getheader("Set-Cookie")


@pytest.mark.parametrize("path", ["/../secret.txt", "/..%2f..%2fsecret.txt", "/file/../secret.txt", "/file/999", "/file/x",
                                  "/thumb/999", "/server.py", "/api/_start", "/api/token", "/api/file_row"])
def test_only_indexed_files_and_known_pages(site, path):
    r, data = site[0](path)
    assert r.status == 404 and b"private" not in (data if isinstance(data, bytes) else b"")


# ---------- content ----------
def test_timeline_thumb_and_ranges(site):
    ask, app, conn, lib = site
    t = ask("/api/timeline")[1]
    assert t["day"] == ["2019-09-01", "2019-08-31", "2019-07-10", ""]
    assert t["cameras"][t["camera"][0]] == "Pixel 9"
    r, data = ask(f"/thumb/{t['id'][0]}")
    assert r.status == 200 and data[8:12] == b"WEBP"
    whole = ask(f"/file/{t['id'][0]}")[1]
    assert whole == (lib / "c.jpg").read_bytes()
    r, part = ask(f"/file/{t['id'][0]}", Range="bytes=10-19")
    assert r.status == 206 and part == whole[10:20]
    assert ask(f"/file/{t['id'][0]}", Range="bytes=-5")[1] == whole[-5:]
    assert ask(f"/file/{t['id'][0]}", Range="bytes=99999999-")[0].status == 416


def test_preview_survives_a_move_and_damaged_files_give_404(site):
    from photovault.web import thumbs
    ask, app, conn, lib = site
    row = dict(conn.execute("SELECT * FROM files WHERE name='a.jpg'").fetchone())
    first = thumbs.get(row)
    assert first and thumbs.get({**row, "path": "Z:\\moved\\a.jpg"}) == first
    (lib / "c.jpg").write_bytes(b"broken")
    fid = conn.execute("SELECT id FROM files WHERE name='c.jpg'").fetchone()[0]
    assert ask(f"/thumb/{fid}")[0].status == 404


def test_backup_job_and_care(site):
    ask, app, conn, lib = site
    assert ask("/api/care")[1]["backup"]["ready"]
    assert ask("/api/backup", "POST", {})[0].status == 200
    app.jobs.thread.join(20)
    job = ask("/api/job")[1]
    assert job["result"]["status"] == "ok" and job["result"]["copied"] == 4 and not job["error"]
    care = ask("/api/care")[1]
    assert care["undated"] == 1 and care["ops"][0]["kind"] == "backup" and care["backup"]["last"]


def test_only_one_job_runs_and_errors_are_reported(site):
    import threading
    app, gate = site[1], threading.Event()
    assert app.jobs.start("slow", lambda c, p, x: gate.wait(10))
    with pytest.raises(ValueError):
        app.scan({})
    gate.set()
    app.jobs.thread.join(10)
    app.jobs.start("bad", lambda c, p, x: 1 / 0)
    app.jobs.thread.join(10)
    assert app.jobs.state["error"] and not app.jobs.state["running"]


# ---------- people ----------
@pytest.fixture
def faces(site):
    """a.jpg and b.jpg show person group 1, c.jpg shows group 2 (4 faces each)."""
    from photovault.ai import store
    ask, app, conn, lib = site
    ai = store.connect()
    for name, h, cl in (("a.jpg", "ha", 1), ("b.jpg", "hb", 1), ("c.jpg", "hc", 2)):
        ai.execute("INSERT INTO seen(path,size,mtime,hash) VALUES (?,1,1,?)", (str(lib / name), h))
        ai.executemany("INSERT INTO face(hash,score,emb,cluster) VALUES (?,?,x'00',?)", [(h, .9, cl)] * 4)
    ai.commit()
    return ask, ai, conn


def test_name_a_group_and_find_the_photos(faces):
    ask, ai, conn = faces
    d = ask("/api/people")[1]
    assert [g["cluster"] for g in d["groups"]] == [1, 2] and d["scanned"] == 3 and d["photos"] == 4
    assert ask("/api/name_group", "POST", {"cluster": 1, "name": " Sam "})[1] == {"faces": 8}
    d = ask("/api/people")[1]
    assert [(p["name"], p["photos"]) for p in d["people"]] == [("Sam", 2)] and len(d["groups"]) == 1
    got = ask(f"/api/person?id={d['people'][0]['id']}")[1]["files"]
    names = {r["name"] for r in conn.execute(f"SELECT name FROM files WHERE id IN ({','.join(map(str, got))})")}
    assert names == {"a.jpg", "b.jpg"}
    assert ask("/api/name_group", "POST", {"cluster": 2, "name": " "})[0].status == 400


def test_hidden_person_is_kept_apart_and_can_come_back(faces):
    from photovault.ai import people
    ask, ai, conn = faces
    pid = ask("/api/hide_group", "POST", {"cluster": 2})[1]["id"]
    d = ask("/api/people")[1]
    assert d["people"] == [] and [p["id"] for p in d["hidden"]] == [pid] and [g["cluster"] for g in d["groups"]] == [1]
    # still known to the scanner, so new faces of the same person are recognised and stay hidden
    assert ai.execute("SELECT COUNT(*) FROM face WHERE person_id=? AND rejected=0", (pid,)).fetchone()[0] == 4
    assert people.parse_query(ai, d["hidden"][0]["name"])[0] == []
    ask("/api/hide_person", "POST", {"id": pid, "hidden": False})
    assert [p["id"] for p in ask("/api/people")[1]["people"]] == [pid]


def test_rename_to_an_existing_name_joins_people(faces):
    ask, ai, conn = faces
    for cl, n in ((1, "Sam"), (2, "Samuel")):
        ask("/api/name_group", "POST", {"cluster": cl, "name": n})
    pid = {p["name"]: p["id"] for p in ask("/api/people")[1]["people"]}
    assert ask("/api/rename_person", "POST", {"id": pid["Samuel"], "name": "sam"})[1]["id"] == pid["Sam"]
    assert [(p["name"], p["photos"]) for p in ask("/api/people")[1]["people"]] == [("Sam", 3)]


# ---------- jobs, undo, two windows ----------
def _wait(app, ask):
    app.jobs.thread.join(20)
    return ask("/api/job")[1]


def test_undo_from_the_page_brings_files_back_into_the_timeline(site):
    from photovault.core import quarantine
    ask, app, conn, lib = site
    path = conn.execute("SELECT path FROM files WHERE name='a.jpg'").fetchone()[0]
    op = quarantine.quarantine_files(conn, app.settings, [(path, None)], "junk", "x")["op"]
    assert len(ask("/api/timeline")[1]["id"]) == 3
    assert ask("/api/undo", "POST", {"id": op})[0].status == 200
    assert _wait(app, ask)["result"] == {"restored": 1, "skipped": 0, "left": 0}
    assert os.path.exists(path) and len(ask("/api/timeline")[1]["id"]) == 4
    ask("/api/undo", "POST", {"id": op})
    assert "can't be undone" in _wait(app, ask)["error"]


def test_settings_changed_in_the_other_window_count_at_once(site, tmp_path):
    ask, app, conn, lib = site
    s = config.Settings.load()
    s.backup_target = str(tmp_path / "Second disk")
    s.save()
    assert ask("/api/care")[1]["backup"]["target"] == s.backup_target
    ask("/api/backup", "POST", {})
    assert _wait(app, ask)["result"]["status"] == "ok"
    assert (tmp_path / "Second disk").is_dir() and not (tmp_path / "Backup").exists()


def test_job_waits_its_turn_when_another_window_works(site):
    from photovault.core import joblock
    ask, app, conn, lib = site
    with joblock.hold():
        ask("/api/backup", "POST", {})
        assert "Another Photo Vault window" in _wait(app, ask)["error"]
    assert conn.execute("SELECT COUNT(*) FROM backups").fetchone()[0] == 0


def test_closing_stops_the_job_and_takes_no_new_one(site):
    ask, app, conn, lib = site
    stopped = []
    app.jobs.start("slow", lambda c, p, x: stopped.append(x.wait(10)))
    app.jobs.close()
    assert stopped == [True] and not app.jobs.thread.is_alive()
    assert ask("/api/scan", "POST", {})[0].status == 400


def test_open_only_starts_photos_and_videos(site, monkeypatch):
    ask, app, conn, lib = site
    (lib / "run.bat").write_text("echo hi")
    scanner.scan(app.settings, conn=conn)
    opened = []
    monkeypatch.setattr(os, "startfile", opened.append, raising=False)
    ids = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM files")}
    assert ask("/api/reveal", "POST", {"id": ids["run.bat"], "open": True})[0].status == 400 and not opened
    assert ask("/api/reveal", "POST", {"id": ids["a.jpg"], "open": True})[0].status == 200
    assert [os.path.basename(p) for p in opened] == ["a.jpg"]


def test_feedback_is_saved_listed_and_removed(site, tmp_path, monkeypatch):
    import base64
    from photovault.core import feedback
    monkeypatch.setattr(config, "APP_DIR", tmp_path / "home")
    ask, app, conn, lib = site
    shot, voice = b"\x89PNG\r\n\x1a\n" + os.urandom(3 << 20), b"\x1a\x45\xdf\xa3voice"  # larger than other requests may be
    body = {"text": "Bigger", "page": "photos", "pictures": [base64.b64encode(shot).decode()], "voice": base64.b64encode(voice).decode()}
    r, d = ask("/api/send_note", "POST", body)
    assert r.status == 200
    folder = os.path.join(feedback.folder(), d["id"])
    assert open(os.path.join(folder, "screenshot-1.png"), "rb").read() == shot
    n = ask("/api/notes")[1]["notes"][0]
    assert (n["text"], n["files"], n["voice"]) == ("Bigger", 2, True)
    assert ask("/api/remove_note", "POST", {"id": "../.."})[0].status == 400
    assert ask("/api/remove_note", "POST", {"id": d["id"]})[0].status == 200 and not os.path.exists(folder)
    assert ask("/api/send_note", "POST", {"text": ""})[0].status == 400


# ---------- acting on selected photos ----------
def _ids(ask, conn):
    ask.lib = ask("/api/timeline")[1]["version"]
    return {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM files WHERE kind IN ('image','video')")}


def test_favourite_and_hidden_marks(site):
    ask, app, conn, lib = site
    path = conn.execute("SELECT path FROM files WHERE name='a.jpg'").fetchone()[0]
    os.utime(path, (1_600_000_000, 1_600_000_000))  # generated files are all written in the same second
    scanner.scan(app.settings, conn=conn)
    ids = _ids(ask, conn)
    assert ask("/api/mark", "POST", {"lib": ask.lib, "ids": [ids["a.jpg"]], "favorite": True, "hidden": True})[0].status == 200
    t = ask("/api/timeline")[1]
    i = t["id"].index(ids["a.jpg"])
    assert t["favorite"][i] == t["hidden"][i] == 1 and sum(t["hidden"]) == 1
    assert ask("/api/mark", "POST", {"lib": ask.lib, "ids": [], "hidden": True})[0].status == 400
    assert ask("/api/mark", "POST", {"lib": ask.lib, "ids": [ids["a.jpg"]], "evil": 1})[0].status == 400


def test_hidden_photos_leave_periods(site):
    ask, app, conn, lib = site
    ids = _ids(ask, conn)
    ask("/api/save_period", "POST", {"name": "All", "first_day": "1990-01-01", "kind": "chapter"})
    before = ask("/api/periods")[1]["periods"][0]["count"]
    tl = ask("/api/timeline")[1]
    ask.lib = tl["version"]
    dated = next(i for i, d in zip(*[tl[k] for k in ("id", "day")]) if d)
    assert dated in ids.values()
    ask("/api/mark", "POST", {"lib": ask.lib, "ids": [dated], "hidden": True})
    assert ask("/api/periods")[1]["periods"][0]["count"] == before - 1


def test_change_date_and_get_the_original_back(site):
    ask, app, conn, lib = site
    pid = _ids(ask, conn)["a.jpg"]
    old = conn.execute("SELECT date_taken, date_src FROM files WHERE name='a.jpg'").fetchone()[:]
    assert ask("/api/set_date", "POST", {"lib": ask.lib, "ids": [pid], "date": "2011-08-01"})[0].status == 200
    assert conn.execute("SELECT substr(date_taken,1,10), date_src FROM files WHERE name='a.jpg'").fetchone()[:] == ("2011-08-01", "manual")
    assert ask("/api/set_date", "POST", {"lib": ask.lib, "ids": [pid], "date": "soon"})[0].status == 400
    assert ask("/api/set_date", "POST", {"lib": ask.lib, "ids": [pid]})[0].status == 200
    assert _wait(app, ask)["result"] == {"redated": 1, "skipped": 0}
    assert conn.execute("SELECT date_taken, date_src FROM files WHERE name='a.jpg'").fetchone()[:] == old


def test_set_aside_goes_to_quarantine_and_can_be_undone(site):
    ask, app, conn, lib = site
    pid = _ids(ask, conn)["a.jpg"]
    path = conn.execute("SELECT path FROM files WHERE id=?", (pid,)).fetchone()[0]
    ask("/api/set_aside", "POST", {"lib": ask.lib, "ids": [pid]})
    assert _wait(app, ask)["result"]["moved"] == 1 and not os.path.exists(path)
    ask("/api/undo", "POST", {"id": ask("/api/care")[1]["ops"][0]["id"]})
    assert _wait(app, ask)["result"]["restored"] == 1 and os.path.exists(path)


def test_an_id_that_now_means_another_file_is_refused(site):
    ask, app, conn, lib = site
    ids = _ids(ask, conn)
    conn.execute("UPDATE files SET size=size+1 WHERE id=?", (ids["a.jpg"],))
    conn.commit()
    for name, body in (("set_aside", {}), ("mark", {"hidden": True}), ("set_date", {"date": "2011-01-01"}), ("copy_to", {})):
        r, d = ask(f"/api/{name}", "POST", {"lib": ask.lib, "ids": [ids["a.jpg"]], **body})
        assert r.status == 400 and "changed" in d["error"]


def test_copy_to_folder_never_overwrites(site, tmp_path):
    ask, app, conn, lib = site
    pid, out = _ids(ask, conn)["a.jpg"], tmp_path / "out"
    out.mkdir()
    (out / "a.jpg").write_bytes(b"mine")
    path = conn.execute("SELECT path FROM files WHERE id=?", (pid,)).fetchone()[0]
    assert ask("/api/copy_to", "POST", {"lib": ask.lib, "ids": [pid]})[1] == {"cancelled": True}
    app.pick_folder = lambda: str(out)
    ask("/api/copy_to", "POST", {"lib": ask.lib, "ids": [pid]})
    assert _wait(app, ask)["result"]["exported"] == 1
    new = [f for f in out.iterdir() if f.name != "a.jpg"]
    assert (out / "a.jpg").read_bytes() == b"mine" and len(new) == 1
    assert new[0].read_bytes() == open(path, "rb").read() and os.path.exists(path)


def test_reused_ids_never_reach_the_wrong_photo(site):
    ask, app, conn, lib = site
    ids = _ids(ask, conn)
    old_lib, a = ask.lib, ids["a.jpg"]
    v = dict(zip(*[ask("/api/timeline")[1][k] for k in ("id", "v")]))[a]
    ask.lib = old_lib
    assert ask(f"/thumb/{a}?v={v}")[0].getheader("Cache-Control").startswith("max-age")
    b = next(i for n, i in ids.items() if n != "a.jpg" and n.endswith(".jpg"))
    conn.execute("UPDATE files SET id=-1 WHERE id=?", (a,))  # another file gets the id, as after a scan
    conn.execute("UPDATE files SET id=? WHERE id=?", (a, b))
    conn.execute("UPDATE files SET id=? WHERE id=-1", (b,))
    conn.commit()
    assert ask(f"/thumb/{a}?v={v}")[0].getheader("Cache-Control") == "no-store"
    ask.lib = ask("/api/timeline")[1]["version"]
    r, d = ask("/api/set_aside", "POST", {"lib": old_lib, "ids": [a]})  # e.g. an Undo button from before
    assert r.status == 400 and "changed" in d["error"]


def test_a_file_replaced_since_the_scan_is_not_set_aside(site):
    ask, app, conn, lib = site
    pid = _ids(ask, conn)["a.jpg"]
    path = conn.execute("SELECT path FROM files WHERE id=?", (pid,)).fetchone()[0]
    open(path, "ab").write(b"new content")
    ask("/api/set_aside", "POST", {"lib": ask.lib, "ids": [pid]})
    r = _wait(app, ask)["result"]
    assert (r["moved"], r["skipped"]) == (0, 1) and os.path.exists(path)


def test_copy_goes_on_after_one_missing_photo(tmp_path):
    from photovault.core import export
    (tmp_path / "b.jpg").write_bytes(b"b")
    (tmp_path / "out").mkdir()
    r = export.copy_to([str(tmp_path / "gone.jpg"), str(tmp_path / "b.jpg")], str(tmp_path / "out"))
    assert (r["exported"], r["failed"]) == (1, 1) and os.listdir(tmp_path / "out") == ["b.jpg"]


def test_caption_people_and_feedback_about_one_photo(site):
    from photovault.core import feedback
    ask, app, conn, lib = site
    pid = _ids(ask, conn)["a.jpg"]
    assert ask("/api/caption", "POST", {"lib": ask.lib, "ids": [pid], "text": "Last day of school"})[1] == {"caption": "Last day of school"}
    d = ask(f"/api/item?id={pid}")[1]
    assert (d["caption"], d["people"]) == ("Last day of school", [])
    r, _ = ask("/api/send_note", "POST", {"text": "This date is wrong", "about": {"lib": ask.lib, "ids": [pid]}})
    assert r.status == 200
    note = feedback.listing()[-1]
    assert note["photo"]["path"].endswith("a.jpg") and note["photo"]["date_taken"].startswith("2019-07-10")
    assert ask("/api/send_note", "POST", {"text": "x", "about": {"lib": "old", "ids": [pid]}})[0].status == 400


def test_memories_leave_out_hidden_people(site):
    import datetime as dt
    from photovault.ai import store
    ask, app, conn, lib = site
    now = dt.date.today()
    old = f"{now.year - 4}{now.isoformat()[4:]}"  # four years ago also exists on a 29 February
    pid = _ids(ask, conn)["a.jpg"]
    ask("/api/set_date", "POST", {"lib": ask.lib, "ids": [pid], "date": old})
    today = ask("/api/periods")[1]["today"]
    assert [(x["day"], x["years"], x["cover"]) for x in today] == [(old, 4, pid)] and today[0]["v"]
    ai = store.connect()
    who = ai.execute("INSERT INTO person(name, hidden) VALUES ('Sam', 1)").lastrowid
    ai.execute("INSERT INTO face(hash, emb, person_id) VALUES ('h', x'00', ?)", (who,))
    path = conn.execute("SELECT path FROM files WHERE id=?", (pid,)).fetchone()[0]
    ai.execute("INSERT INTO seen(path, hash) VALUES (?, 'h')", (path,))
    ai.commit()
    assert ask("/api/periods")[1]["today"] == [] and ask(f"/api/item?id={pid}")[1]["people"] == []
    ai.execute("UPDATE person SET hidden=0")
    ai.commit()
    assert [p["name"] for p in ask(f"/api/item?id={pid}")[1]["people"]] == ["Sam"] and len(ask("/api/periods")[1]["today"]) == 1
