import base64
import gzip
import http.client
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from PIL import Image

from photovault.ai import learn
from photovault.core import config, db, junk, marks, periods, places, scanner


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
    ask.port = srv.server_port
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


def test_covers_change_until_one_is_chosen(site):
    ask, app, conn, lib = site
    pid = periods.save(conn, "Everything", "2000-01-01")
    conn.execute("UPDATE files SET kind='image', camera='Cam', date_src='exif', date_taken='2019-07-0' || id || ' 10:00:00'")
    conn.commit()
    ids = {r["id"]: r["path"] for r in conn.execute("SELECT id, path FROM files")}
    odd, hidden, chat = list(ids)[:3]
    conn.execute("UPDATE files SET camera=NULL WHERE id=?", (chat,))
    marks.mark(conn, [hidden], hidden=True)

    def seen(**kw):
        return {periods.listing(conn, **kw)[0]["cover"] for _ in range(60)}
    assert seen() == set(ids) - {hidden, chat}
    assert seen(without={ids[odd]}) == set(ids) - {hidden, chat, odd}
    p = periods.listing(conn, without={ids[odd]})[0]
    assert p["cover"] not in p["pics"] and set(p["pics"]) | {p["cover"]} == set(ids) - {hidden, chat, odd}
    assert periods.listing(conn, without={ids[odd]})[0]["count"] == len(ids) - 1  # it only is no cover
    assert seen(without=set(ids.values())) == {None}
    assert ask("/api/cover", "POST", {"period": pid, "file": chat})[0].status == 200
    assert seen() == {chat} and periods.listing(conn)[0]["fixed"]
    ask("/api/cover", "POST", {"period": pid, "file": None})
    assert len(seen()) > 1 and not periods.listing(conn)[0]["fixed"]
    periods.set_cover(conn, pid, hidden)
    assert hidden not in seen()


def test_hidden_people_and_papers_are_no_covers(faces):
    ask, ai, conn = faces
    periods.save(conn, "Everything", "2000-01-01")
    conn.execute("UPDATE files SET kind='image', camera='Cam', date_src='exif', date_taken='2019-07-01 10:00:00' WHERE name IN ('a.jpg','b.jpg','c.jpg')")
    conn.execute("UPDATE files SET date_src='mtime' WHERE name NOT IN ('a.jpg','b.jpg','c.jpg')")
    conn.commit()
    ids = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM files")}
    ask("/api/hide_group", "POST", {"cluster": 2})
    ai.execute("INSERT INTO tag(id,name,kind) VALUES (1,'receipt','thing')")
    ai.execute("INSERT INTO photo_tag(hash,tag_id) VALUES ('ha',1)")
    ai.commit()
    assert {ask("/api/periods")[1]["periods"][0]["cover"] for _ in range(20)} == {ids["b.jpg"]}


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


def test_backup_to_two_drives(site, tmp_path, monkeypatch):
    from photovault.ai import paths as ai_paths, store
    from photovault.core import originals, phone
    ask, app, conn, lib = site
    on = lambda p: next((n for n in "EF" if str(p).lower().startswith(str(tmp_path / n).lower())), "PC")
    monkeypatch.setattr(originals, "disk_of", on)
    monkeypatch.setattr(originals, "plugged_in", lambda p: on(p) != "PC")
    monkeypatch.setattr(originals, "volume_of", lambda p: os.stat(p) and "volume " + on(p))
    monkeypatch.setattr(phone, "_roots", lambda: [str(tmp_path / n) for n in "EF" if (tmp_path / n).is_dir()])
    s = config.Settings.load()
    for n in "EF":
        (tmp_path / n / "Mine").mkdir(parents=True)
        phone.add_target(s, str(tmp_path / n / "Mine"))["name"] = "Drive " + n
    s.save()
    store.connect().close()
    b = ask("/api/care")[1]["backup"]
    assert b["ready"] and [(d["name"], d["ready"], d["last"]) for d in b["drives"]] == [("Drive E", True, None), ("Drive F", True, None)]
    (tmp_path / "F").rename(tmp_path / "away")
    ask("/api/backup", "POST", {})
    r = _wait(app, ask)["result"]
    assert r["status"] == "incomplete" and r["error_list"] == ["Drive F: It is not connected"] and r["copied"] == 4
    assert (tmp_path / "E" / "Mine" / "_PhotoVault_Database" / ai_paths.AI_DB.name).exists()
    b = ask("/api/care")[1]["backup"]
    assert b["ready"] and [(d["ready"], bool(d["last"])) for d in b["drives"]] == [(True, True), (False, False)]
    (tmp_path / "E").rename(tmp_path / "away too")
    b = ask("/api/care")[1]["backup"]
    assert not b["ready"] and b["message"] == "Connect one of the drives."


def _js(call, file="app.js", cut=(("const num = ", "const monthName"), ("function backedUp(", "function confirmUndo("))):
    """The result of a few functions of the page, without a browser."""
    node = shutil.which("node")
    if not node:
        pytest.skip("needs Node.js")
    text = (Path(config.__file__).parents[1] / "web" / "static" / file).read_text(encoding="utf-8")
    parts = [text[(a := text.index(start)):text.index(end, a)] for start, end in cut]
    fake = """const said = [], dialog = { replaceChildren: (...x) => said.push(...x.flat(9)), showModal() {} };
              const h = (tag, a, ...kids) => tag === "button" ? [] : kids, act = f => f;"""
    r = subprocess.run([node, "-"], input=f"{fake}\n{''.join(parts)}\nconsole.log(JSON.stringify({call}))", capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_the_page_says_what_else_there_is_to_know_about_a_backup():
    r = {"status": "ok", "copied": 1, "updated": 0, "originals": 0, "drives": [{"name": "Blue", "status": "ok"}], "error_list": [], "notices": []}
    done = "Backup finished on Blue, 1 file copied"
    assert _js(f"backedUp({json.dumps(r)})") == done
    assert _js(f"backedUp({json.dumps({**r, 'left_out': ['1 file in Old is not in this backup'], 'uncovered': ['Old']})})") == done  # Care shows that
    less = "Blue: There are far fewer faces than in the last backup, 0 instead of 500. The copy from before stays there as ai until 2027-01-02.db"
    assert _js(f"backedUp({json.dumps({**r, 'notices': [less]})})") == f"{done}. {less}"
    bad = {**r, "status": "incomplete", "error_list": ["Red: It is not connected"], "notices": [less]}
    assert _js(f"backedUp({json.dumps(bad)})") == f"{done}. Red: It is not connected. {less}"
    assert _js(f"(askBackup({json.dumps({**r, 'ask': 'One\nTwo', 'notices': [less]})}), said)") == ["Is this right?", less, "One", "Two"]


def test_backup_asks_before_a_large_part_is_archived(site):
    ask, app, conn, lib = site

    def back_up(body):
        assert ask("/api/backup", "POST", body)[0].status == 200
        app.jobs.thread.join(20)
        job = ask("/api/job")[1]
        assert not job["error"], job
        return job["result"]
    for i in range(30):
        (lib / f"n{i}.jpg").write_bytes(b"%d" % i)
    assert back_up({})["status"] == "ok"
    for i in range(30):
        (lib / f"n{i}.jpg").unlink()
    r = back_up({"yes": True})  # not an answer to a question
    assert r["ask"] and r["archived"] == 0
    assert back_up({"yes": r["yes"]})["archived"] == 30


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
        ai.executemany("INSERT INTO face(hash,score,emb,cluster) VALUES (?,?,x'0000803f',?)", [(h, .9, cl)] * 4)
    ai.commit()
    return ask, ai, conn


def test_name_a_group_and_find_the_photos(faces):
    ask, ai, conn = faces
    d = ask("/api/people")[1]
    assert [g["cluster"] for g in d["groups"]] == [1, 2] and d["scanned"] == 3 and d["photos"] == 4
    assert ask("/api/name_group", "POST", {"cluster": 1, "name": " Sam "})[1].items() >= {"faces": 8, "name": "Sam"}.items()
    d = ask("/api/people")[1]
    assert [(p["name"], p["photos"]) for p in d["people"]] == [("Sam", 2)] and len(d["groups"]) == 1
    got = ask(f"/api/person?id={d['people'][0]['id']}")[1]["files"]
    names = {r["name"] for r in conn.execute(f"SELECT name FROM files WHERE id IN ({','.join(map(str, got))})")}
    assert names == {"a.jpg", "b.jpg"}
    assert ask("/api/name_group", "POST", {"cluster": 2, "name": " "})[0].status == 400


def test_only_groups_that_look_like_somebody_are_asked_about(faces):
    from photovault.ai import learn
    ask, ai, conn = faces
    ai.execute("INSERT INTO face(hash,score,emb,cluster) VALUES ('hc',.9,x'0000803f',3)")
    sam = ai.execute("INSERT INTO person(name) VALUES ('Sam')").lastrowid
    learn.ready(ai)
    ai.execute("INSERT INTO question SELECT id, ?, .8 FROM face WHERE cluster=2", (sam,))
    ai.commit()
    d = ask("/api/people")[1]
    assert [g["cluster"] for g in d["groups"]] == [2, 1] and d["rest"] == [] and not d["learned"]  # it has not learned yet, so all are shown
    ai.execute("INSERT INTO meta VALUES ('learned', '{\"faces\": 0, \"version\": 1}')")
    ai.commit()
    d = ask("/api/people")[1]
    assert [(g["cluster"], g["guess"]["name"]) for g in d["groups"]] == [(2, "Sam")] and d["all_groups"] == 1 and [g["cluster"] for g in d["rest"]] == [1]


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


def test_other_names(faces):
    ask, ai, conn = faces
    ask("/api/name_group", "POST", {"cluster": 1, "name": "Samuel Stone"})
    pid = ask("/api/people")[1]["people"][0]["id"]

    def rename(who, name, *also):
        return ask("/api/rename_person", "POST", {"id": who, "name": name, "also": list(also)})
    assert rename(pid, "Samuel Stone", " Sammy", "sammy", "", "samuel stone", "Uncle  S")[0].status == 200
    assert ask(f"/api/person?id={pid}")[1]["also"] == ["Sammy", "Uncle S"] == ask("/api/people")[1]["people"][0]["also"]
    for text in ("Samuel Stone", "sammy", "uncle s", "samuel", "Stone"):
        assert len(ask(f"/api/search?q={text.replace(' ', '%20')}")[1]["ids"]) == 2, text
    # another group under the nickname is the same person
    assert ask("/api/name_group", "POST", {"cluster": 2, "name": "SAMMY"})[1].items() >= {"faces": 4, "name": "Samuel Stone"}.items()
    assert [(p["id"], p["photos"]) for p in ask("/api/people")[1]["people"]] == [(pid, 3)]
    assert rename(pid, "Sammy", "Samuel")[1].items() >= {"id": pid}.items()  # the nickname becomes the name
    assert ask(f"/api/person?id={pid}")[1]["also"] == ["Samuel"]
    ask("/api/rename_person", "POST", {"id": pid, "name": "Sam"})  # without a list they stay
    assert ask(f"/api/person?id={pid}")[1]["also"] == ["Samuel"]
    assert ask("/api/rename_person", "POST", {"id": pid, "name": "Sam", "also": "x"})[0].status == 400


def test_wrong_faces_can_be_taken_out(faces):
    ask, ai, conn = faces
    got = ask("/api/group?cluster=1")[1]["faces"]
    assert len(got) == 8 and ask("/api/people?show=1")[1]["all_groups"] == 2 and len(ask("/api/people?show=1")[1]["groups"]) == 1
    assert ask("/api/name_group", "POST", {"cluster": 1, "name": "Sam", "without": got[:4]})[1]["faces"] == 4
    d = ask("/api/people")[1]
    assert sorted(g["size"] for g in d["groups"]) == [4, 4] and d["groups"][1]["cluster"] == 2  # the others can still be named, and come first
    pid = d["people"][0]["id"]
    mine = ask(f"/api/group?person={pid}")[1]["faces"]
    assert sorted(mine) == sorted(got[4:])
    other = ask("/api/group?cluster=2")[1]["faces"][0]
    assert ask("/api/take_out", "POST", {"id": pid, "faces": mine + [other]})[1].items() >= {"faces": 4}.items()  # only faces of this person
    d = ask("/api/people")[1]
    assert sorted(g["size"] for g in d["groups"]) == [4, 4, 4] and d["people"][0]["photos"] == 0
    assert ask("/api/take_out", "POST", {"id": pid, "faces": "x"})[0].status == 400


def test_a_list_from_a_moment_ago_still_counts(site):
    """The page takes over a new list in the background, so a click can still come with the one before."""
    ask, app, conn, lib = site
    old = ask("/api/timeline")[1]
    new = ask("/api/timeline")[1]
    pid = old["id"][0]
    for d in (old, new):
        assert ask("/api/mark", "POST", {"lib": d["version"], "ids": [pid], "favorite": True})[0].status == 200
    conn.execute("UPDATE files SET path=path || 'x' WHERE id=?", (pid,))  # the id now means another file
    conn.commit()
    assert ask("/api/mark", "POST", {"lib": old["version"], "ids": [pid], "favorite": True})[0].status >= 400
    assert ask("/api/timeline")[1]["version"] == ask("/api/timeline")[1]["version"]  # nothing was written: the same list
    for n in range(5):
        conn.execute("UPDATE files SET camera=? WHERE id=?", (f"Camera {n}", pid))
        conn.commit()
        ask("/api/timeline")
    other = old["id"][1]
    assert ask("/api/mark", "POST", {"lib": old["version"], "ids": [other], "favorite": True})[0].status >= 400
    assert ask("/api/mark", "POST", {"ids": [other], "favorite": True})[0].status >= 400


def test_one_face_taken_out_can_still_be_named(faces):
    ask, ai, conn = faces
    got = ask("/api/group?cluster=1")[1]["faces"]
    ask("/api/name_group", "POST", {"cluster": 1, "name": "Sam", "without": got[:1]})
    assert {g["size"] for g in ask("/api/people")[1]["groups"]} == {1, 4}
    pid, left = ask("/api/people")[1]["people"][0]["id"], ask("/api/people")[1]["groups"][0]["cluster"]
    for what in ("name_group", "hide_group"):  # a second window that still shows the whole group
        assert ask(f"/api/{what}", "POST", {"cluster": 1, "name": "Sam"})[0].status == 400
    ask("/api/take_out", "POST", {"id": pid, "faces": got[1:2]})
    d = ask("/api/people")[1]
    assert sorted(g["size"] for g in d["groups"]) == [1, 1, 4] and d["all_groups"] == 3
    assert ask("/api/name_group", "POST", {"cluster": left, "name": "Lena", "without": got[:1]})[0].status == 400  # nobody left
    assert ask("/api/take_out", "POST", {"id": pid, "faces": got[2:3] + ["x"]})[0].status == 400
    assert ai.execute("SELECT person_id FROM face WHERE id=?", (got[2],)).fetchone()[0] == pid
    assert len(ask("/api/people")[1]["people"]) == 1
    ask("/api/name_group", "POST", {"cluster": left, "name": "Lena"})
    assert [(p["name"], p["faces"]) for p in ask("/api/people")[1]["people"]] in ([("Sam", 6), ("Lena", 1)], [("Lena", 1), ("Sam", 6)])


def test_commas_and_forgotten_names(faces):
    ask, ai, conn = faces
    got = ask("/api/group?cluster=1")[1]["faces"]
    assert ask("/api/name_group", "POST", {"cluster": 1, "name": "forgot", "without": got[:1]})[1].items() >= {"faces": len(got) - 1, "name": "Forgot 1"}.items()
    pid = ask("/api/people")[1]["people"][0]["id"]
    assert ask("/api/rename_person", "POST", {"id": pid, "name": "Sam Stone, Sammy"})[0].status == 200
    p = ask("/api/people")[1]["people"][0]
    assert (p["name"], p["also"]) == ("Sam Stone", ["Sammy"])
    assert ask("/api/rename_person", "POST", {"id": pid, "name": " , "})[0].status == 400
    other = ask("/api/name_group", "POST", {"cluster": 2, "name": "Sam Stone (cousin)"})[1]["name"]
    two = next(p["id"] for p in ask("/api/people")[1]["people"] if p["name"] == other)
    assert other == "Sam Stone (cousin)" and ask("/api/rename_person", "POST", {"id": two, "name": other, "also": ["Sammo"]})[1]["id"] == two  # stays apart


def test_labels_and_asking_again(faces):
    ask, ai, conn = faces
    assert ask("/api/label_group", "POST", {"cluster": 1, "label": "cat"})[0].status == 400
    pid = ask("/api/label_group", "POST", {"cluster": 1, "label": "stranger"})[1]["id"]
    ask("/api/hide_group", "POST", {"cluster": 2})
    d = ask("/api/people")[1]
    assert d["people"] == d["groups"] == d["nobody"] == [] and [p["id"] for p in d["stranger"]] == [pid] and len(d["hidden"]) == 1
    assert ask(f"/api/person?id={pid}")[1]["kind"] == "stranger"
    assert ask("/api/ask_again", "POST", {"people": [{"id": pid, "name": "Stranger 1"}, d["hidden"][0]]})[1].items() >= {"asked": 2, "shown": 0}.items()
    d = ask("/api/people")[1]
    assert d["hidden"] == d["stranger"] == [] and sorted(g["size"] for g in d["groups"]) == [4, 8]
    assert ask("/api/ask_again", "POST", {"people": "1"})[0].status == 400


def test_family_tree(faces):
    ask, ai, conn = faces
    ask("/api/name_group", "POST", {"cluster": 1, "name": "Ben"})
    me = ask("/api/people")[1]["people"][0]["id"]
    assert "change" in ask("/api/family_me", "POST", {"id": me})[1]
    r = ask("/api/family_add", "POST", {"to": me, "role": "sibling", "name": "Nora"})[1]  # their parents are not known yet
    assert {p["name"] for p in ask("/api/family")[1]["people"]} >= {"Ben", "Nora"}
    assert {p["name"] for p in ask("/api/people?show=1")[1]["people"]} == {"Ben", "Nora"}  # and nobody called "? 1"
    assert ask("/api/family_add", "POST", {"to": me, "role": "cat", "name": "X"})[0].status == 400
    # Nora's faces turn up under another name: joined, she keeps her place
    ask("/api/name_group", "POST", {"cluster": 2, "name": "Nono"})
    two = next(p["id"] for p in ask("/api/people")[1]["people"] if p["name"] == "Nono")
    assert ask("/api/rename_person", "POST", {"id": r["id"], "name": "Nono"})[1]["id"] == two
    assert two in {p["id"] for p in ask("/api/family")[1]["people"]}
    assert ask("/api/family_undo", "POST", {"change": r["change"]})[0].status == 400  # would bring back who is gone
    assert ask("/family.js")[0].status == ask("/family.css")[0].status == 200


def test_circles_and_taking_back(faces):
    ask, ai, conn = faces
    ask("/api/name_group", "POST", {"cluster": 1, "name": "Ben"})
    ai.execute("INSERT INTO face(hash,score,emb,cluster) VALUES ('ha',.9,x'00',2)")  # the second group is in a.jpg too
    ai.commit()
    ask("/api/name_group", "POST", {"cluster": 2, "name": "Nora"})
    ben, nora = (next(p["id"] for p in ask("/api/people")[1]["people"] if p["name"] == n) for n in ("Ben", "Nora"))
    r = ask("/api/circle_make", "POST", {"name": "Band", "ids": [ben, nora]})[1]
    c = ask(f"/api/circle?id={r['id']}")[1]
    name = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM files")}
    assert [name[i] for i in c["together"]] == ["a.jpg"] and sorted(name[i] for i in c["all"]) == ["a.jpg", "b.jpg", "c.jpg"]
    top = ask("/api/people")[1]["top"]
    assert top["friends"]["circles"] == ["Band"] and top["friends"]["people"] == len(top["friends"]["faces"]) == 2 and top["family"]["people"] == 0
    assert ask("/api/friends")[1]["ideas"] == [] and ask("/api/people?show=1")[1]["top"] is None
    assert ask("/api/person_join", "POST", {"id": nora, "into": ben})[1] == {"together": 1, "undo": None}  # two faces in one photo: asks first
    j = ask("/api/person_join", "POST", {"id": nora, "into": ben, "sure": True})[1]
    assert j["id"] == ben and [p["id"] for p in ask(f"/api/circle?id={r['id']}")[1]["people"]] == [ben]
    assert ask("/api/people_undo", "POST", {"n": r["undo"]})[0].status == 400  # only the last one
    assert ask("/api/people_undo", "POST", {"n": j["undo"]})[0].status == 200
    assert {p["id"] for p in ask(f"/api/circle?id={r['id']}")[1]["people"]} == {ben, nora}
    forgot = ask("/api/move_faces", "POST", {"id": nora, "faces": [ask(f"/api/group?person={nora}")[1]["faces"][0]], "name": "forgot"})[1]["person"]
    assert ask("/api/person_join", "POST", {"id": ben, "into": forgot, "sure": True})[1]["id"] == ben  # the real name stays
    for bad in ({"id": ben, "into": 999}, {"id": ben, "into": ben}):
        assert ask("/api/person_join", "POST", bad)[0].status == 400
    assert ask("/api/circle?id=99")[0].status == 404
    assert all(ask(f"/{f}")[0].status == 200 for f in ("people.js", "circles.js", "people.css"))


def test_later_and_split(faces):
    ask, ai, conn = faces
    r = ask("/api/ask_later", "POST", {"cluster": 1})[1]
    d = ask("/api/people")[1]
    assert [g["cluster"] for g in d["groups"]] == [2] and [g["cluster"] for g in d["later"]] == [1] and d["all_groups"] == 1
    ask("/api/people_undo", "POST", {"n": r["undo"]})
    got = ask("/api/group?cluster=1")[1]["faces"]
    new = ask("/api/split_group", "POST", {"cluster": 1, "faces": got[:2]})[1]["cluster"]
    assert {g["cluster"]: g["size"] for g in ask("/api/people")[1]["groups"]} == {1: 6, 2: 4, new: 2}
    assert ask("/api/split_group", "POST", {"cluster": 1, "faces": "x"})[0].status == 400


def test_questions_and_moving_faces(faces):
    ask, ai, conn = faces
    assert ask("/api/learn", "POST", {})[1] == {"little": True}  # a few faces are not enough
    ask("/api/name_group", "POST", {"cluster": 1, "name": "Ben"})
    d = ask("/api/people")[1]
    ben = d["people"][0]["id"]
    assert d["questions"] == d["same"] == 0 and d["behind"] > 0 and d["unclear"] == []
    face, path = ai.execute("SELECT f.id, s.path FROM face f JOIN seen s ON s.hash=f.hash WHERE f.person_id IS NULL AND f.rejected=0").fetchone()
    learn.questions(ai)
    ai.execute("INSERT INTO question VALUES (?,?,.4)", (face, ben))
    ai.commit()
    q = ask(f"/api/questions?person={ben}")[1]
    known = conn.execute("SELECT id FROM files WHERE path=?", (path,)).fetchone()
    assert [x["face"] for x in q["questions"]] == [face] and (q["questions"][0]["photo"] or {}).get("id") == (known and known["id"])
    assert ask(f"/api/face_photo?face={face}")[1]["photo"].items() <= q["questions"][0]["photo"].items() and ask("/api/face_photo?face=999999")[1] == {"photo": None}
    assert ask(f"/api/person?id={ben}")[1]["questions"] == ask("/api/people")[1]["questions"] == 1
    a = ask("/api/answer", "POST", {"face": face, "person": ben, "yes": True})[1]
    assert ai.execute("SELECT person_id, manual FROM face WHERE id=?", (face,)).fetchone()[:] == (ben, 1)
    assert ask("/api/undo_answer", "POST", a)[0].status == 200 and ask("/api/undo_answer", "POST", a)[0].status == 400
    assert ask("/api/same_person", "POST", {"a": ben, "b": 999, "yes": True})[0].status == 400  # it was not asked
    assert ask("/api/undo_same", "POST", {"joined": 1})[0].status == 400
    mine = [r[0] for r in ai.execute("SELECT id FROM face WHERE person_id=?", (ben,))]
    assert ask("/api/move_faces", "POST", {"id": ben, "faces": mine[:1], "name": "Nora"})[1]["name"] == "Nora"
    t = ask("/api/timeline")[1]
    files = ask(f"/api/person?id={ben}")[1]["files"]
    if files:
        r = ask("/api/move_faces", "POST", {"id": ben, "ids": files[:1], "lib": t["version"], "name": "Nora"})[1]
        assert r["faces"] >= 1 and files[0] not in ask(f"/api/person?id={ben}")[1]["files"]
        assert ask("/api/move_faces", "POST", {"id": ben, "ids": files[:1], "lib": "old", "name": "Nora"})[0].status == 400
    assert ask("/api/move_faces", "POST", {"id": ben, "faces": mine[:1], "name": "Nora"})[0].status == 400


def test_faces_from_the_side_are_asked_about(faces):
    ask, ai, conn = faces
    face = ai.execute("SELECT id FROM face WHERE hash='hc'").fetchone()[0]
    ai.execute("UPDATE face SET side=.2, cluster=-1, x1=.1, y1=.2, x2=.3, y2=.4 WHERE id=?", (face,))
    ai.execute("INSERT INTO face(hash,score,emb,cluster,side) VALUES ('gone',.9,x'0000803f',-1,.2)")  # its photo is not in the library
    ai.commit()
    assert ask("/api/people")[1]["sides"] == 1
    d = ask("/api/questions?side=1")[1]
    assert d["same"] == [] and [(q["face"], q["else"]) for q in d["questions"]] == [(face, [])] and d["questions"][0]["photo"]["at"] == [.1, .2, .3, .4]
    assert {"part", "place", "also"} <= d["questions"][0]["photo"].keys()
    r = ask("/api/strangers", "POST", {"faces": [face]})[1]
    assert r["faces"] == 1 and ask("/api/questions?side=1")[1]["questions"] == []
    ask("/api/people_undo", "POST", {"n": r["undo"]})
    ai.execute("INSERT INTO unlikely(face_id) VALUES (?)", (face,))
    ai.commit()
    d = ask("/api/questions?side=1")[1]
    assert d["questions"] == [] and d["rest"] == 1 and ask("/api/people")[1]["sides"] == 0 and [q["face"] for q in ask("/api/questions?side=1&rest=1")[1]["questions"]] == [face]
    ai.execute("DELETE FROM unlikely")
    ai.commit()
    r = ask("/api/this_is", "POST", {"face": face, "label": "unclear"})[1]
    assert ask("/api/questions?side=1")[1]["questions"] == []
    ask("/api/people_undo", "POST", {"n": r["undo"]})
    assert ask("/api/people")[1]["sides"] == 1


def test_an_old_page_changes_nothing(faces):
    ask, ai, conn = faces
    ai.execute("UPDATE face SET cluster=cluster+10")
    ai.commit()
    assert ask("/api/name_group", "POST", {"cluster": 1, "name": "Sam"})[0].status == 400
    assert ask("/api/hide_group", "POST", {"cluster": 1})[0].status == 400
    d = ask("/api/people")[1]
    assert d["people"] == d["hidden"] == [] and [g["size"] for g in d["groups"]] == [8, 4]


def test_nicknames_of_hidden_and_deleted_people(faces):
    from photovault.ai import people
    ask, ai, conn = faces
    ask("/api/name_group", "POST", {"cluster": 1, "name": "Ben Stone"})
    ben = people.find_person(ai, "Ben Stone")
    people.set_also_called(ai, ben, ["Benny; B, Stone", "Benny"])
    assert people.also_called(ai, ben) == ["Benny B Stone", "Benny"]
    people.set_hidden(ai, ben, True)
    assert ask("/api/name_group", "POST", {"cluster": 2, "name": "Benny"})[1].items() >= {"faces": 4, "name": "Benny"}.items()
    assert [(p["name"], p["photos"]) for p in ask("/api/people")[1]["people"]] == [("Benny", 1)]
    # an older version joins people without knowing about other names
    other = people.find_person(ai, "Benny")
    people.set_also_called(ai, other, ["Jam"])
    ai.execute("UPDATE face SET person_id=? WHERE person_id=?", (ben, other))
    ai.execute("DELETE FROM person WHERE id=?", (other,))
    ai.commit()
    assert people.find_person(ai, "Jam") is None
    new = people.person_id(ai, "Carla")
    assert new == other and people.also_called(ai, new) == []  # the id is used again, the nickname is not


def test_two_people_with_the_same_first_name(faces):
    from photovault.ai import people
    ask, ai, conn = faces
    ask("/api/name_group", "POST", {"cluster": 1, "name": "Sam Stone"})
    ask("/api/name_group", "POST", {"cluster": 2, "name": "Sam Lake"})
    a, b = (people.find_person(ai, n) for n in ("Sam Stone", "Sam Lake"))
    found = lambda text: len(ask("/api/search?q=" + text.replace(" ", "%20"))[1]["ids"])  # noqa: E731
    assert (found("sam"), found("sam stone"), found("lake")) == (3, 2, 1)
    assert people.find_person(ai, "Sam") is None  # a first name alone never joins two people
    for p in (a, b):
        people.set_also_called(ai, p, ["Boss"])
    assert found("boss") == 3 and ask("/api/name_group", "POST", {"cluster": 9, "name": "boss"})[0].status == 400
    assert ask("/api/name_group", "POST", {"cluster": 9, "name": "Nobody"})[0].status == 400 and people.find_person(ai, "Nobody") is None
    assert people.parse_query(ai, "boss at the lake") == (["Sam Lake"], "boss at the")
    people.set_also_called(ai, b, ["Sam"])
    assert found("sam") == 1  # somebody's own name goes before a part of another one
    people.set_hidden(ai, b, True)
    assert found("lake") == 0 and found("sam") == 2
    people.set_hidden(ai, b, False)
    assert ask("/api/rename_person", "POST", {"id": a, "name": "Sam"})[1].items() >= {"id": a}.items()  # a nickname of somebody else joins nobody
    assert len(ask("/api/people")[1]["people"]) == 2
    people.rename_person(ai, a, "Sam Stone")
    people.merge_persons(ai, b, a)
    assert people.also_called(ai, a) == ["Boss", "Sam Lake", "Sam"] and found("sam lake") == 3
    assert ai.execute("SELECT COUNT(*) FROM alias WHERE person_id=?", (b,)).fetchone()[0] == 0


# ---------- jobs, undo, two windows ----------
def _wait(app, ask, short=False):
    (app.short if short else app.jobs).thread.join(20)
    return ask("/api/job" + ("?short=1" if short else ""))[1]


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
    app.jobs.WAIT = .2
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
    assert _wait(app, ask, True)["result"]["moved"] == 1 and not os.path.exists(path)
    ask("/api/undo", "POST", {"id": ask("/api/care")[1]["ops"][0]["id"]})
    assert _wait(app, ask)["result"]["restored"] == 1 and os.path.exists(path)


def test_setting_aside_waits_for_a_long_job(site):
    from photovault.core import joblock
    ask, app, conn, lib = site
    pid = _ids(ask, conn)["a.jpg"]
    with joblock.hold():
        assert ask("/api/set_aside", "POST", {"lib": ask.lib, "ids": [pid]})[0].status == 200
        time.sleep(.3)
        assert ask("/api/job?short=1")[1]["running"] and (lib / "a.jpg").exists()
    r = _wait(app, ask, True)
    assert r["result"]["moved"] == 1 and not r["error"]
    with joblock.hold():
        ask("/api/undo", "POST", {"id": r["result"]["op"], "short": True})
        ask("/api/cancel", "POST", {"short": True})
        assert _wait(app, ask, True)["error"] == "Stopped"


def test_a_selection_is_never_lost(site):
    ask, app, conn, lib = site
    ids = _ids(ask, conn)
    a, b, c = (ids[f"{x}.jpg"] for x in "abc")
    save = lambda page, which: ask("/api/save_picks", "POST", {"page": page, "lib": ask.lib, "ids": which})[0].status
    back = lambda page, of=app: of.picks({"page": page, "lib": next(reversed(of.seen))})["ids"]
    assert save("tidy/documents", [a, b, c]) == save("periods/1", [a]) == 200
    again = type(app)()  # the app was closed
    again.timeline({})
    assert sorted(back("tidy/documents", again)) == sorted([a, b, c]) and back("periods/1", again) == [a] and back("other", again) == []
    # b becomes a lighter copy, c is replaced by something else
    was = conn.execute("SELECT * FROM files WHERE id=?", (b,)).fetchone()
    conn.execute("""INSERT INTO lightened(op_id, path, key, was, size, mtime, hash, orig_size, orig_mtime, orig_hash, stage, qpath, drive, ts, state)
                    VALUES (1,?,'k','w',11,5.5,'h',?,?,'o','s','q','d',1,'in')""", (was["path"], was["size"], was["mtime"]))
    conn.execute("UPDATE files SET size=11, mtime=5.5 WHERE id=?", (b,))
    conn.execute("UPDATE files SET size=12 WHERE id=?", (c,))
    conn.commit()
    assert sorted(back("tidy/documents")) == sorted([a, b])
    assert sorted(ask("/api/follow", "POST", {"lib": ask.lib, "ids": [a, b, c]})[1]["ids"]) == sorted([a, b])
    assert ask("/api/mark", "POST", {"lib": ask.lib, "ids": [a, b, c], "favorite": True})[0].status == 200  # those that are still the same
    ask("/api/timeline")
    assert sorted(back("tidy/documents")) == sorted([a, b])
    save("tidy/documents", [])
    assert back("tidy/documents") == [] and back("periods/1", again) == [a]
    (config.APP_DIR / "selection.json").write_text("[1", encoding="utf-8")
    assert back("periods/1") == []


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
    r = _wait(app, ask, True)["result"]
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


# ---------- search, map, tidying up, edits ----------
def finish(app):
    for _ in range(300):
        if not app.jobs.state["running"]:
            return app.jobs.state
        time.sleep(0.05)
    raise AssertionError("the job did not finish")


@pytest.fixture
def series(site):
    """Three nearly identical photos, taken two seconds apart."""
    ask, app, conn, lib = site
    base = Image.effect_noise((80, 60), 90).resize((960, 720)).convert("RGB")
    for n in range(3):
        ex = Image.Exif()
        ex.get_ifd(0x8769)[36867] = f"2020:05:05 10:00:0{n * 2}"
        base.save(lib / f"s{n}.jpg", quality=80 + n, exif=ex)
        os.utime(lib / f"s{n}.jpg", (1_610_000_000 + n,) * 2)
    scanner.scan(app.settings, conn=conn)
    ask("/api/find_suggestions", "POST", {})
    assert not finish(app).get("error")
    return ask, app, conn, lib


def test_search_and_map(site):
    ask, app, conn, lib = site
    t, names = ask("/api/timeline")[1], dict(conn.execute("SELECT name, id FROM files").fetchall())
    r = ask("/api/search?q=july%202019")[1]
    assert r["ids"] == [names["a.jpg"]] and r["understood"][0]["kind"] == "date" and len(t["id"]) == 4
    assert ask("/api/search?q=")[0].status == 200 and "people" in ask("/api/hints")[1]
    assert ask("/api/map")[1] == {"points": []}
    c = http.client.HTTPConnection("127.0.0.1", ask.port, timeout=10)
    c.request("GET", "/outline", headers={"Cookie": f"pv={app.token}"})
    r = c.getresponse()
    assert r.getheader("Content-Encoding") == "gzip" and json.loads(gzip.decompress(r.read()))
    c.close()
    assert ask("/outline", Cookie="")[0].status == 403


def test_series_is_suggested_and_can_be_kept(series):
    ask, app, conn, lib = series
    lib_now, s = ask("/api/timeline")[1]["version"], ask("/api/suggestions")[1]
    assert s["ready"] and len(s["series"]) == 1 and len(s["series"][0]["ids"]) == 3 and len(os.listdir(lib)) == 7
    assert ask("/api/keep", "POST", {"ids": s["series"][0]["ids"], "lib": lib_now, "series": True})[0].status == 200
    assert ask("/api/suggestions")[1]["series"] == []
    ask("/api/find_suggestions", "POST", {})
    finish(app)
    assert ask("/api/suggestions")[1]["series"] == []


def test_suggestions_are_still_there_after_closing_the_app(series):
    ask, app, conn, lib = series
    again = type(app)()
    assert again.found == (list(app.found[0]), list(app.found[1]), app.found[2]) and len(again.suggestions({})["series"]) == 1
    ids = app.found[0][0]["ids"]
    os.utime(lib / "s1.jpg", (1_650_000_000,) * 2)
    scanner.scan(app.settings, conn=conn)
    assert again.suggestions({})["series"] == []  # one of them is different now
    ask("/api/keep", "POST", {"ids": ids, "lib": ask("/api/timeline")[1]["version"], "series": True})
    assert type(app)().found[0] == []
    for bad in ("[1, 2", "[]", '[[{"ids": []}], [], {}]', '[[], [{"kind": "blurry"}], {}]', '[[{"best": 1}], [], {}]'):
        (config.APP_DIR / "suggestions.json").write_text(bad, encoding="utf-8")
        assert type(app)().found is None


def test_old_suggestions_never_reach_another_photo(series):
    ask, app, conn, lib = series
    old = ask("/api/suggestions")[1]["series"][0]["ids"][0]
    name = conn.execute("SELECT name FROM files WHERE id=?", (old,)).fetchone()[0]
    os.remove(lib / name)
    photo(str(lib / "wedding.jpg"), "2021:01:01 12:00:00", (9, 9, 9))
    conn.execute("DELETE FROM files WHERE id=?", (old,))
    conn.commit()
    scanner.scan(app.settings, conn=conn)
    conn.execute("UPDATE files SET id=? WHERE name='wedding.jpg'", (old,))  # ids are given out again
    conn.commit()
    now = ask("/api/timeline")[1]["version"]
    assert ask("/api/suggestions")[1]["series"] == []
    r, d = ask("/api/set_aside", "POST", {"ids": [old], "lib": now, "suggested": True})
    assert r.status == 400 and "Look again" in d["error"] and (lib / "wedding.jpg").exists()


def test_favourite_leaves_the_suggestions(site):
    ask, app, conn, lib = site
    Image.new("RGB", (640, 480), (5, 5, 5)).save(lib / "Screenshot_20230508-101010.jpg")
    os.utime(lib / "Screenshot_20230508-101010.jpg", (1_620_000_000,) * 2)
    scanner.scan(app.settings, conn=conn)
    ask("/api/find_suggestions", "POST", {})
    finish(app)
    now, k = ask("/api/timeline")[1]["version"], ask("/api/suggestions")[1]["kinds"]
    shot = next(x for x in k if x["kind"] == "screenshots")["ids"]
    ask("/api/mark", "POST", {"ids": shot, "lib": now, "favorite": True})
    assert not [x for x in ask("/api/suggestions")[1]["kinds"] if set(shot) & set(x["ids"])]


def test_edit_makes_a_second_photo(site):
    ask, app, conn, lib = site
    t, before = ask("/api/timeline")[1], {f: (lib / f).read_bytes() for f in os.listdir(lib)}
    sel = {"ids": [t["id"][2]], "lib": t["version"]}
    assert ask(f"/api/item?id={sel['ids'][0]}")[1]["editable"]
    assert set(ask("/api/auto_edit", "POST", sel)[1]) >= {"light", "contrast", "warmth", "colour"}
    assert ask("/api/save_edit", "POST", {**sel, "edit": {"rotate": 45}})[0].status == 400
    assert ask("/api/save_edit", "POST", {**sel, "edit": {"rotate": 90}})[0].status == 200
    assert finish(app)["result"]["edited"] == "a (edited).jpg"
    with Image.open(lib / "a (edited).jpg") as img:
        assert img.size == (480, 640)
    assert {f: (lib / f).read_bytes() for f in before} == before and len(ask("/api/timeline")[1]["id"]) == 5


def test_spoken_caption(site, monkeypatch):
    from photovault.web import speech
    ask = site[0]
    sound = {"voice": base64.b64encode(b"sound").decode()}
    monkeypatch.setattr(speech, "available", lambda: False)
    assert ask("/api/say", "POST", sound)[0].status == 400
    monkeypatch.setattr(speech, "available", lambda: True)
    monkeypatch.setattr(speech, "PYTHON", sys.executable)
    monkeypatch.setattr(speech, "CODE", "import sys; print('[en] ' + sys.stdin.buffer.read().decode() + ' heard')")
    assert ask("/api/say", "POST", sound)[1] == {"text": "sound heard"}


def test_a_failing_map_does_not_fail_the_scan(site, monkeypatch):
    ask, app, conn, lib = site
    monkeypatch.setattr(places, "update", lambda *a: (_ for _ in ()).throw(OSError("no city file")))
    ask("/api/scan", "POST", {})
    done = finish(app)
    assert not done["error"] and done["result"]["places_failed"]


def test_series_needs_the_photo_that_stays(series):
    ask, app, conn, lib = series
    now, s = ask("/api/timeline")[1]["version"], ask("/api/suggestions")[1]["series"][0]
    go = [i for i in s["ids"] if i != s["best"]]
    os.remove(conn.execute("SELECT path FROM files WHERE id=?", (s["best"],)).fetchone()[0])  # in Explorer, not scanned yet
    r, d = ask("/api/set_aside", "POST", {"ids": go, "lib": now, "suggested": True})
    assert r.status == 400 and "should stay" in d["error"] and len(os.listdir(lib)) == 6


def test_lighter_copies_from_the_page_and_back(site, tmp_path, monkeypatch):
    ask, app, conn, lib = site
    from photovault.core import importer, originals
    big = lib / "big.jpg"
    Image.merge("RGB", [Image.effect_noise((640, 480), 40) for _ in range(3)]).save(big, quality=98)
    os.utime(big, (1_630_000_000,) * 2)
    drive, phone, original = tmp_path / "Drive", tmp_path / "Phone", big.read_bytes()
    for d in (drive, phone):
        d.mkdir()
        (d / "big.jpg").write_bytes(original)
    monkeypatch.setattr(originals, "disk_of", lambda p: "drive" if str(p).startswith(str(drive)) else "PC")
    scanner.scan(app.settings, conn=conn)
    i = conn.execute("SELECT id FROM files WHERE name='big.jpg'").fetchone()[0]
    marks.mark(conn, [i], hidden=True)
    assert ask("/api/lighten", "POST", {})[0].status == 400
    app.pick_folder = lambda: None
    assert ask("/api/find_originals", "POST", {})[1] == {"cancelled": True}
    app.pick_folder = lambda: str(drive)
    ask("/api/find_originals", "POST", {})
    assert finish(app)["result"]["originals"] == 1
    d = ask("/api/light")[1]
    assert d["plan"]["ready"]["files"] == 1 and "ids" not in d["plan"]["ready"] and d["known"] == 1 and big.read_bytes() == original
    ask("/api/lighten", "POST", {})
    done = finish(app)
    assert not done["error"] and done["result"]["lighter"] == 1 and big.stat().st_size < len(original)
    assert ask("/api/light")[1]["waiting_files"] == 1 and (drive / "big.jpg").read_bytes() == original
    t = ask("/api/timeline")[1]
    assert sum(t["hidden"]) == 1
    r = importer.import_folder(conn, app.settings, str(phone), "Phone")  # the full version is known already
    assert (r["copied"], r["already"]) == (0, 1)
    ask("/api/undo", "POST", {"id": done["result"]["op"]})
    assert not finish(app)["error"] and big.read_bytes() == original and sum(ask("/api/timeline")[1]["hidden"]) == 1


# ---------- phone ----------
@pytest.fixture
def pixel(site, tmp_path, monkeypatch):
    """The site with a pretend phone, and the folders E and F as external drives."""
    from tests import test_phone
    (tmp_path / "phone side").mkdir()
    e = test_phone.Env(tmp_path / "phone side")
    for owner, name, value in e.fakes():
        if name != "APP_DIR":
            monkeypatch.setattr(owner, name, value)
    e.start()
    for d in "EF":
        (e.tmp / d / "Mine").mkdir(parents=True)
    for i in range(3):
        e.shoot(f"{i}.jpg", mtime=int(time.time()) - i * 40 * 86400 - 60)
    e.shoot("Screenshot_1.png", b"no real picture", folder="Pictures/Screenshots/")
    return e


def _phone_job(site, name, **body):
    ask, app = site[:2]
    r, j = ask("/api/" + name, "POST", body)
    assert r.status == 200, j
    j = _wait(app, ask)
    assert not j["error"], j
    return j["result"]


def test_phone_from_connecting_to_clearing(site, pixel):
    ask, app = site[:2]
    folders = [str(pixel.tmp / d / "Mine") for d in "EF"]
    app.pick_folder = lambda: folders.pop(0)
    for _ in "EF":
        assert ask("/api/add_drive", "POST", {})[0].status == 200
    page = ask("/api/phone")[1]
    assert page["state"] == "ready" and page["new"] is None and [t["state"] for t in page["targets"]] == ["ready"] * 2
    before = pixel.names()
    assert _phone_job(site, "phone_look") == {"phone_new": 4}
    new = ask("/api/phone")[1]["new"]
    assert new["fits"] and [(g["kind"], g["files"]) for g in new["groups"]] == [("screenshots", 1)]
    assert _phone_job(site, "phone_copy", leave=["screenshots"])["phone_copied"] == 3
    assert pixel.names() == before, "copying must not change the phone"
    clear = ask("/api/phone")[1]["clear"]
    assert clear["files"] == 3 and [(c["days"], c["two"], c["files"]) for c in clear["choices"]] == [(0, True, 3), (30, True, 2)]
    r, _ = ask("/api/phone_clear", "POST", {"list": clear["list"], "days": 30, "two": True, "files": 3})  # another number than the user was shown
    assert r.status >= 400 and pixel.names() == before
    r, _ = ask("/api/phone_clear", "POST", {"list": "older", "days": 30, "two": True, "files": 2})  # what another list showed
    assert r.status >= 400 and pixel.names() == before
    assert _phone_job(site, "phone_clear", list=clear["list"], days=30, two=True, files=2)["phone_cleared"] == 2
    names = pixel.names()
    assert "DCIM/Camera/0.jpg" in names and sum(".trashed-" in n for n in names) == 2
    assert ask("/api/phone_clear", "POST", {"list": clear["list"], "days": 0, "two": True, "files": 1})[0].status >= 400, "a list counts only once"


def test_phone_page_without_a_phone(site, pixel):
    ask = site[0]
    pixel.set(devices=[])
    page = ask("/api/phone")[1]
    assert page["state"] == "no_phone" and page["new"] is None and page["clear"] is None
    assert ask("/api/phone_copy", "POST", {})[0].status >= 400
    assert ask("/api/phone_clear", "POST", {"days": 0, "two": False, "files": 0})[0].status >= 400


def _series_job(series):
    """The tidy-up request for a whole series while a long job is running: it has to wait."""
    ask, app, conn, lib = series
    now, s = ask("/api/timeline")[1]["version"], ask("/api/suggestions")[1]["series"][0]
    return ask, app, conn, lib, now, s, [i for i in s["ids"] if i != s["best"]]


def _path(conn, i):
    return conn.execute("SELECT path FROM files WHERE id=?", (i,)).fetchone()[0]


def test_what_should_stay_is_looked_at_again_after_waiting(series):
    from photovault.core import joblock
    ask, app, conn, lib, now, s, go = _series_job(series)
    with joblock.hold():
        assert ask("/api/set_aside", "POST", {"ids": go, "lib": now, "suggested": True})[0].status == 200
        os.remove(_path(conn, s["best"]))
    d = _wait(app, ask, True)
    assert "should stay" in d["error"] and all(os.path.exists(_path(conn, i)) for i in go)


def test_a_skipped_photo_is_not_the_one_that_stays(series):
    ask, app, conn, lib, now, s, go = _series_job(series)
    os.remove(_path(conn, s["best"]))
    conn.execute("UPDATE files SET size=size+1 WHERE id=?", (go[0],))  # edited and scanned again
    conn.commit()
    r, d = ask("/api/set_aside", "POST", {"ids": go, "lib": now, "suggested": True})
    assert r.status == 400 and all(os.path.exists(_path(conn, i)) for i in go)


def test_photos_that_were_left_out_are_reported(site, tmp_path):
    ask, app, conn, lib = site
    ids, out = _ids(ask, conn), tmp_path / "stick"
    out.mkdir()
    app.pick_folder = lambda: str(out)
    a, b = ids["a.jpg"], next(v for k, v in ids.items() if k != "a.jpg")
    conn.execute("UPDATE files SET size=size+1 WHERE id=?", (a,))
    conn.commit()
    ask("/api/copy_to", "POST", {"lib": ask.lib, "ids": [a, b]})
    r = _wait(app, ask)["result"]
    assert (r["exported"], r["asked"]) == (1, 2)
    assert ask("/api/mark", "POST", {"lib": ask.lib, "ids": [a, b], "hidden": True})[1] == {"count": 1, "ids": [b]}


@pytest.mark.parametrize("at", [(.4, .3, .6, .5), (.74, .95, .79, .998), (0, 0, .03, .02), (.1, .1, .95, .9), (.5, .5, .5, .5)])
def test_the_face_in_a_photo_is_seen_from_close_by(at):
    cut = (("function closeUp(", "function closer("),)
    here, away = _js(f"[closeUp({list(at)}), closeUp({list(at)}, 9, -9)]", "more.js", cut)
    x1, y1, x2, y2 = at
    assert 1.8 <= here["z"] <= 12
    for c in (here, away):  # the photo always fills the frame, also when the pointer goes far
        assert all(1 - c["z"] - 1e-9 <= c[k] <= 1e-9 for k in "xy")
    if max(x2 - x1, y2 - y1) < .5:  # all of the face is in the frame
        for a, b, k in ((x1, x2, "x"), (y1, y2, "y")):
            assert -1e-9 <= a * here["z"] + here[k] and b * here["z"] + here[k] <= 1 + 1e-9


def _kind(app, conn, ids):  # as if they had been found as almost black
    found = {r[0]: tuple(r)[1:] for r in conn.execute("SELECT id, path, size, mtime FROM files")}
    app.found = app.found[0] if app.found else [], [{"kind": "blank", "title": "Almost black", "why": "", "ids": ids}], found


def _aside(ask, app, ids, suggested):
    r, d = ask("/api/set_aside", "POST", {"ids": ids, "lib": ask("/api/timeline")[1]["version"], "suggested": suggested})
    while app.short.state["running"]:
        time.sleep(.02)
    return (r.status, d["error"]) if r.status != 200 else (200, app.short.state["result"]["moved"], app.short.state["result"]["skipped"])


def test_single_photos_go_also_if_the_rest_of_their_series_is_gone(series):
    ask, app, conn, lib = series
    s = ask("/api/suggestions")[1]["series"][0]
    other = conn.execute(f"SELECT id FROM files WHERE id NOT IN ({','.join(map(str, s['ids']))})").fetchone()[0]
    _kind(app, conn, [s["best"], other])
    assert _aside(ask, app, [i for i in s["ids"] if i != s["best"]], "series") == (200, 2, 0)
    status, error = _aside(ask, app, [s["best"], other], "series")
    assert status == 400 and "should stay" in error  # on the page that says so
    assert _aside(ask, app, [s["best"], other], "kind") == (200, 2, 0)
    assert not conn.execute("SELECT 1 FROM files WHERE id IN (?,?)", (s["best"], other)).fetchone()


def test_one_changed_photo_does_not_hold_up_the_others(series):
    ask, app, conn, lib = series
    a, b = [r[0] for r in conn.execute("SELECT id FROM files ORDER BY id LIMIT 2")]
    _kind(app, conn, [a, b])
    app.found[2][a] = ("elsewhere.jpg", 1, 1.0)  # the suggestion was about another file
    assert _aside(ask, app, [a, b], "kind") == (200, 1, 1)
    assert [r[0] for r in conn.execute("SELECT id FROM files WHERE id IN (?,?)", (a, b))] == [a]
    status, error = _aside(ask, app, [a], "kind")
    assert status == 400 and "Look again" in error


def test_a_suggestion_can_be_kept_and_that_can_be_undone(series):
    ask, app, conn, lib = series
    a, b = [r[0] for r in conn.execute("SELECT id FROM files ORDER BY id LIMIT 2")]
    _kind(app, conn, [a, b])
    shown = lambda: [k["ids"] for k in ask("/api/suggestions")[1]["kinds"]]  # noqa: E731
    now = ask("/api/timeline")[1]["version"]
    assert shown() == [[a, b]]
    ask("/api/keep", "POST", {"ids": [a], "lib": now})
    assert shown() == [[b]] and len(ask("/api/suggestions")[1]["series"]) == 1
    ask("/api/keep", "POST", {"ids": [a], "lib": now, "undo": True})
    assert shown() == [[a, b]] and not conn.execute("SELECT 1 FROM kept_suggestions").fetchone()
    ask("/api/keep", "POST", {"ids": [a, b], "lib": now})
    assert shown() == [] and not {a, b} & {i for k in junk.find(conn) for i in k["ids"]}
