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
    scanner.scan(s, conn=conn)
    srv, app, url = server.serve(s)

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
