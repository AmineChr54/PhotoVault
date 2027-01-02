"""Which folders may be backed up together, and when a backup asks first (#33)."""
import os
import shutil
import subprocess

import pytest

from photovault.core import backup, config, db


def write(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


@pytest.fixture
def env(tmp_path):
    pics = tmp_path / "Pictures"
    write(pics / "Camera" / "a.jpg", b"A")
    s = config.Settings(library_roots=[str(pics / "Camera")], organized_root=str(pics / "Photos"),
                        quarantine_dir=str(pics / "_Q"), backup_sources=[str(pics / "Camera")],
                        backup_target=str(tmp_path / "PhotoVault_Backup"))
    conn = db.connect(tmp_path / "lib.db")
    yield s, conn, pics, tmp_path
    conn.close()


def junction(link, to):
    os.makedirs(to, exist_ok=True)
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(to)], check=True, capture_output=True)
    return str(link)


@pytest.fixture
def subst():
    """A drive letter for a folder."""
    made = []

    def make(folder):
        letter = next(c for c in "QWVTSR" if not os.path.exists(f"{c}:\\")) + ":"
        subprocess.run(["subst", letter, str(folder)], check=True, capture_output=True)
        made.append(letter)
        return letter + "\\"
    yield make
    for letter in made:
        subprocess.run(["subst", letter, "/D"], check=True, capture_output=True)


def spellings(path, tmp, subst):
    """The same existing folder, written in every way Windows knows."""
    p = str(path)
    out = [p.upper(), p + "\\", p.replace("\\", "/"), "\\\\?\\" + p, junction(tmp / "link", p),
           os.path.join(subst(os.path.dirname(p)), os.path.basename(p))]
    share = "\\\\localhost\\" + p.replace(":", "$")
    return out + ([share, "\\\\?\\UNC\\" + share[2:]] if os.path.isdir(share) else [])


def files(folder):
    return sorted(os.path.relpath(os.path.join(dp, f), folder) for dp, _, fs in os.walk(folder) for f in fs)


# ---------- layouts ----------
def test_the_usual_layout_is_fine(env):
    s, conn, pics, tmp = env
    write(pics / "Photos" / "b.jpg")
    s.library_roots.append(str(pics / "Photos"))
    s.backup_sources.append(str(pics / "Photos"))
    assert backup.layout_problem(s) == ""
    for _ in range(2):
        assert backup.run(conn, s)["status"] == "ok"


def test_a_whole_drive_as_backup_folder_may_hold_other_folders(env, monkeypatch, subst):
    s, conn, pics, tmp = env
    monkeypatch.setattr(backup, "_whole_drive", lambda p: True)  # tests have no drive of their own
    write(tmp / "disk" / "Old" / "Trips" / "b.jpg")
    s.backup_target = str(tmp / "disk")
    s.backup_sources.append(str(tmp / "disk" / "Old" / "Trips"))
    s.library_roots.append(str(tmp / "disk" / "Old"))
    assert backup.layout_problem(s) == ""


@pytest.mark.parametrize("which", ["library", "organized", "quarantine", "source"])
def test_originals_in_a_mirror_are_refused_and_stay(env, subst, which):
    s, conn, pics, tmp = env
    inside = tmp / "PhotoVault_Backup" / "Camera" / "Mine"
    write(inside / "only.jpg", b"the only one")
    for path in spellings(inside, tmp, subst):
        s.library_roots, s.organized_root = [str(pics / "Camera")], str(pics / "Photos")
        s.quarantine_dir, s.backup_sources = str(pics / "_Q"), [str(pics / "Camera")]
        if which == "library":
            s.library_roots.append(path)
        elif which == "organized":
            s.organized_root = path
        elif which == "quarantine":
            s.quarantine_dir = path
        else:
            s.backup_sources.insert(0, path)
        with pytest.raises(RuntimeError, match="Choose another backup folder"):
            backup.run(conn, s)
        assert files(tmp / "PhotoVault_Backup") == [r"Camera\Mine\only.jpg"], path


def test_backup_folder_in_a_source_is_refused(env, subst):
    s, conn, pics, tmp = env
    for path in spellings(pics / "Camera", tmp, subst):
        s.backup_sources = [path]
        for target in (pics / "Camera", pics / "Camera" / "Backup" / "New"):  # the last one does not exist yet
            s.backup_target = str(target)
            with pytest.raises(RuntimeError, match="is inside"):
                backup.run(conn, s)
    assert files(pics) == [r"Camera\a.jpg"]


def test_source_in_the_backup_folder_is_refused(env, subst):
    s, conn, pics, tmp = env
    s.backup_target = str(tmp)
    with pytest.raises(RuntimeError, match="inside the backup folder"):
        backup.run(conn, s)
    s.backup_target = str(pics)  # its mirror would be the folder itself
    for path in spellings(pics / "Camera", tmp, subst)[:4]:
        s.backup_sources = [path]
        with pytest.raises(RuntimeError, match="part of the backup itself"):
            backup.run(conn, s)
    assert files(pics) == [r"Camera\a.jpg"]


def test_two_sources_with_the_same_mirror_are_refused(env):
    s, conn, pics, tmp = env
    write(tmp / "card" / "CAMERA" / "b.jpg")
    s.backup_sources.append(str(tmp / "card" / "CAMERA"))
    assert "both called" in backup.layout_problem(s)
    write(tmp / "card" / "Other" / "b.jpg")
    s.backup_sources[1] = str(tmp / "card" / "Other")
    junction(tmp / "PhotoVault_Backup" / "Other", tmp / "PhotoVault_Backup" / "Camera" / "x")
    assert "into the same folder" in backup.layout_problem(s)


@pytest.mark.parametrize("name", [backup.ARCHIVE, backup.DB_DIR.upper(), backup.ARCHIVE.lower()])
def test_names_the_backup_uses_itself(env, name):
    s, conn, pics, tmp = env
    write(pics / name / "b.jpg")
    s.backup_sources.append(str(pics / name))
    with pytest.raises(RuntimeError, match="has a name the backup uses itself"):
        backup.run(conn, s)
    assert not os.path.exists(s.backup_target)


# ---------- listed twice ----------
def test_a_folder_listed_twice_is_backed_up_once(env, subst):
    s, conn, pics, tmp = env
    write(pics / "Camera" / "Trip" / "b.jpg")
    first = s.backup_sources[0]
    s.backup_sources += [*spellings(pics / "Camera", tmp, subst), str(pics / "Camera" / "Trip")]
    assert backup._sources(s) == [first]
    r = backup.run(conn, s)
    assert (r["status"], r["copied"]) == ("ok", 2)
    assert sorted(os.listdir(s.backup_target)) == ["Camera", backup.DB_DIR]
    v = backup.verify(s, full=True, conn=conn)
    assert (v["checked"], v["missing"], v["extra"]) == (2, [], [])
    s.backup_sources.reverse()  # the outer folder counts, wherever it is in the list
    assert len(backup._sources(s)) == 1 and not backup._sources(s)[0].endswith("Trip")


def test_a_missing_folder_in_a_source_is_still_reported(env):
    s, conn, pics, tmp = env
    gone = str(pics / "Camera" / "Gone")
    s.backup_sources.append(gone)
    r = backup.run(conn, s)
    assert (r["copied"], r["missing_sources"], r["status"]) == (1, [gone], "incomplete")


@pytest.mark.parametrize("late", [False, True])  # late: the link turns up after the mirror was listed
@pytest.mark.parametrize("case", ["library above the mirror", "in no setting", "organized, empty", "same name", "own source folder"])
def test_a_link_in_a_mirror_changes_nothing_where_it_leads(env, monkeypatch, case, late):
    s, conn, pics, tmp = env
    s.backup_target = str(tmp / "Backup")
    theirs, link = tmp / "Trips", tmp / "Backup" / "Camera" / "Sub"
    write(pics / "Camera" / "Sub" / "new.jpg", b"new")
    if case == "library above the mirror":
        s.library_roots = [str(tmp)]
    elif case == "organized, empty":
        theirs = pics / "Photos"
    elif case == "same name":
        write(theirs / "new.jpg", b"another one")
    elif case == "own source folder":
        theirs = pics / "Camera" / "Sub"
    if case != "organized, empty":
        write(theirs / "2019" / "only.jpg", b"the only one")
    os.makedirs(theirs, exist_ok=True)
    os.makedirs(link.parent)
    before = {f: (theirs / f).read_bytes() for f in files(theirs)}
    junction(link, theirs)
    if late:
        monkeypatch.setattr(backup, "_mirror_listing", lambda src, dst, cancel=None, errors=None, unfinished=None: backup._listing(dst, cancel))
    r = backup.run(conn, s)
    assert {f: (theirs / f).read_bytes() for f in files(theirs)} == before
    assert r["archived"] == 0 and not os.path.exists(tmp / "Backup" / backup.ARCHIVE)
    if late:  # looked like nothing to do if the link leads to the very same files
        return
    assert (r["status"], r["copied"]) == ("incomplete", 1) and "Sub is a link" in r["error_list"][0]
    assert db.get_meta(conn, "last_backup") is None
    v = backup.verify(s, full=True, conn=conn)
    assert str(pics / "Camera" / "Sub" / "new.jpg") in v["missing"] and "Sub is a link" in v["problems"][0]


def test_a_mirror_that_is_a_link_is_left_alone(env):
    s, conn, pics, tmp = env
    write(tmp / "Trips" / "only.jpg", b"the only one")
    os.makedirs(s.backup_target)
    junction(tmp / "PhotoVault_Backup" / "Camera", tmp / "Trips")
    with pytest.raises(RuntimeError, match="Camera is a link"):
        backup.run(conn, s)
    assert files(tmp / "Trips") == ["only.jpg"]


def test_a_link_in_a_source(env):
    s, conn, pics, tmp = env
    write(tmp / "elsewhere" / "b.jpg")
    junction(pics / "Camera" / "More", tmp / "elsewhere")  # backed up like a folder
    assert (backup.run(conn, s)["status"], files(tmp / "PhotoVault_Backup" / "Camera")) == ("ok", [r"More\b.jpg", "a.jpg"])
    for to in (s.backup_target, tmp / "PhotoVault_Backup" / "Camera", tmp):  # the last one holds the backup
        junction(pics / "Camera" / "Disk", to)
        for _ in range(2):
            r = backup.run(conn, s)
            assert (r["status"], r["copied"]) == ("incomplete", 0) and "leads to the backup" in r["error_list"][0]
        os.rmdir(pics / "Camera" / "Disk")
    assert files(tmp / "PhotoVault_Backup" / "Camera") == [r"More\b.jpg", "a.jpg"] and backup.run(conn, s)["status"] == "ok"


@pytest.mark.parametrize("what", ["folder", "file"])
def test_what_cannot_be_read_in_a_mirror_is_not_replaced(env, monkeypatch, what):
    s, conn, pics, tmp = env
    for i in range(50):
        write(pics / "Camera" / "Trip" / f"{i}.jpg", b"%d" % i)
    backup.run(conn, s)
    for i in range(50):
        write(pics / "Camera" / "Trip" / f"{i}.jpg", b"changed %d" % i)
    write(pics / "Camera" / "new.jpg")
    at = str(tmp / "PhotoVault_Backup" / "Camera" / "Trip") + (r"\7.jpg" if what == "file" else "")
    name = "stat" if what == "file" else "scandir"
    real = getattr(os, name)

    def broken(path=".", *a, **k):
        if str(path) == at:
            raise PermissionError(13, "no access", at)
        return real(path, *a, **k)
    monkeypatch.setattr(os, name, broken)
    r = backup.run(conn, s)
    if what == "file":
        r = backup.run(conn, s, yes=r["yes"])
    monkeypatch.undo()
    assert r["status"] == "incomplete" and any("no access" in x for x in r["error_list"])
    assert (tmp / "PhotoVault_Backup" / "Camera" / "Trip" / "7.jpg").read_bytes() == b"7"
    assert (r["copied"], r["updated"]) == (1, 49 if what == "file" else 0)


def test_restore_goes_to_the_folder_that_is_backed_up(env):
    s, conn, pics, tmp = env
    write(pics / "Camera" / "Trip" / "a.jpg")
    write(tmp / "Trip" / "b.jpg")
    s.backup_sources = [str(pics / "Camera" / "Trip"), str(pics / "Camera"), str(tmp / "Trip")]
    assert backup.run(conn, s)["status"] == "ok"
    os.remove(tmp / "Trip" / "b.jpg")
    assert backup.restore(s, str(tmp / "PhotoVault_Backup" / "Trip" / "b.jpg")) == str(tmp / "Trip" / "b.jpg")


def test_verify_names_a_bad_layout(env):
    s, conn, pics, tmp = env
    s.backup_target = str(pics)
    assert "part of the backup itself" in backup.verify(s, conn=conn)["problems"][0]


def test_a_mirror_in_a_library_folder_still_works(env):
    s, conn, pics, tmp = env
    s.library_roots = [str(tmp)]
    backup.run(conn, s)
    write(pics / "Camera" / "a.jpg", b"A new one")
    r = backup.run(conn, s)
    assert (r["status"], r["updated"]) == ("ok", 1)
    assert len(files(tmp / "PhotoVault_Backup" / backup.ARCHIVE)) == 1


# ---------- whole drives ----------
def test_system_folders_of_a_whole_drive_are_left_out(env, monkeypatch, subst):
    s, conn, pics, tmp = env
    write(tmp / "stick" / "a.jpg")
    write(tmp / "stick" / "Trip" / "$RECYCLE.BIN" / "b.jpg")  # only at the top they belong to Windows
    write(tmp / "stick" / "$Recycle.Bin" / "S-1" / "old.jpg")
    write(tmp / "stick" / "System Volume Information" / "x.dat")
    drive = subst(tmp / "stick")
    s.backup_sources = [drive]
    mirror = backup.dest_for(s, drive)
    write(os.path.join(mirror, "$RECYCLE.BIN", "before.jpg"))  # from an older version
    real = os.scandir

    def scandir(path="."):
        if "System Volume" in str(path):
            raise PermissionError("no access")
        return real(path)
    monkeypatch.setattr(os, "scandir", scandir)
    r = backup.run(conn, s)
    assert (r["status"], r["copied"], r["archived"]) == ("ok", 2, 0), r
    assert files(mirror) == [r"$RECYCLE.BIN\before.jpg", r"Trip\$RECYCLE.BIN\b.jpg", "a.jpg"]
    assert backup.verify(s, conn=conn)["problems"] == backup.verify(s, conn=conn)["extra"] == []


def test_such_names_in_a_normal_folder_are_backed_up(env):
    s, conn, pics, tmp = env
    write(pics / "Camera" / "$RECYCLE.BIN" / "b.jpg")
    assert backup.run(conn, s)["copied"] == 2


# ---------- asking first ----------
def many(pics, n=100):
    for i in range(n):
        write(pics / "Camera" / f"{i}.jpg", b"%d" % i)


@pytest.mark.parametrize("how", ["gone", "different"])
def test_a_large_part_is_only_archived_after_a_yes(env, how):
    s, conn, pics, tmp = env
    many(pics)
    assert backup.run(conn, s)["status"] == "ok"
    before, last = files(s.backup_target), db.get_meta(conn, "last_backup")
    for i in range(50):
        p = pics / "Camera" / f"{i}.jpg"
        os.remove(p) if how == "gone" else write(p, b"something else")
    write(pics / "Camera" / "new.jpg")
    for yes in (None, {}, {"other": 999}, {str(pics / "Camera"): 49}):  # also when it got more since the yes
        r = backup.run(conn, s, yes=yes)
        assert "50 of 101 files" in r["ask"] and r["status"] != "ok" and (r["copied"], r["archived"]) == (0, 0)
        assert files(s.backup_target) == before and db.get_meta(conn, "last_backup") == last
    assert len(backup.history(conn)) == 1
    assert backup.plan(s, conn=conn)["ask"] == [{"src": str(pics / "Camera"), "files": 50, "of": 101}]
    r = backup.run(conn, s, yes=r["yes"])
    assert (r["status"], r["copied"]) == ("ok", 1) and "ask" not in r
    assert len(files(tmp / "PhotoVault_Backup" / backup.ARCHIVE)) == 50


def test_a_small_part_needs_no_yes(env):
    s, conn, pics, tmp = env
    many(pics, 200)
    backup.run(conn, s)
    for i in range(40):
        os.remove(pics / "Camera" / f"{i}.jpg")
    assert backup.run(conn, s)["archived"] == 40
    shutil.rmtree(pics / "Camera")
    many(pics, 1)
    assert "ask" in backup.run(conn, s)


def test_many_small_sources_are_looked_at_together(env):
    s, conn, pics, tmp = env
    s.backup_sources = [str(pics / f"S{i}") for i in range(5)]
    for src in s.backup_sources:
        for k in range(10):
            write(os.path.join(src, f"{k}.jpg"), b"%d" % k)
    backup.run(conn, s)
    for src in s.backup_sources[:3]:
        for k in range(9):
            os.remove(os.path.join(src, f"{k}.jpg"))
    r = backup.run(conn, s)
    assert r["yes"] == dict.fromkeys(s.backup_sources[:3], 9) and r["archived"] == 0
    assert backup.run(conn, s, yes=r["yes"])["archived"] == 27


def test_an_empty_source_is_no_finished_backup(env):
    s, conn, pics, tmp = env
    os.makedirs(pics / "Photos")
    s.backup_sources = [str(pics / "Photos")]
    with pytest.raises(RuntimeError, match="is empty"):
        backup.run(conn, s)
    s.backup_sources.append(str(pics / "Camera"))
    r = backup.run(conn, s)  # another one was backed up, so it is only mentioned
    assert (r["status"], r["copied"], r["errors"]) == ("ok", 1, 0) and "is empty" in r["notices"][0]


# ---------- the disk goes away ----------
def test_backup_disk_unplugged_while_copying(env, monkeypatch):
    s, conn, pics, tmp = env
    many(pics, 5)
    real = backup.hashing.copy_with_hash

    def copy(src, dst, cancel=None):
        if src.endswith("3.jpg"):
            os.rename(s.backup_target, tmp / "unplugged")
        return real(src, dst, cancel)
    monkeypatch.setattr(backup.hashing, "copy_with_hash", copy)
    r = backup.run(conn, s)
    assert r["status"] == "failed: The backup disk was disconnected" and db.get_meta(conn, "last_backup") is None
    assert len(files(pics)) == 6
    monkeypatch.undo()
    os.rename(tmp / "unplugged", s.backup_target)
    assert backup.run(conn, s)["status"] == "ok"


def test_backup_disk_unplugged_before(env):
    s, conn, pics, tmp = env
    letter = next(c for c in "QWVTSR" if not os.path.exists(f"{c}:\\"))
    for target in (f"{letter}:\\", f"{letter}:\\PhotoVault_Backup"):
        s.backup_target = target
        assert backup.target_ready(s) == (False, f"Backup disk {letter}: is not connected")
        for job in (lambda: backup.run(conn, s), lambda: backup.verify(s, conn=conn)):
            with pytest.raises(RuntimeError, match="not connected"):
                job()
    assert backup.history(conn) == []


# ---------- the classic window ----------
def test_the_classic_page_asks_and_lists_problems(env, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    widgets = pytest.importorskip("PySide6.QtWidgets")
    from types import SimpleNamespace

    from photovault.ui import pages_b
    app = widgets.QApplication.instance() or widgets.QApplication([])
    s, conn, pics, tmp = env
    monkeypatch.setattr(config.Settings, "save", lambda self: None)
    many(pics)
    backup.run(conn, s)
    for i in range(50):
        os.remove(pics / "Camera" / f"{i}.jpg")
    s.backup_sources.append(str(pics / "Gone"))
    signal = SimpleNamespace(connect=lambda fn: None)
    page = pages_b.BackupPage(SimpleNamespace(settings=s, conn=conn, tasks=SimpleNamespace(busyChanged=signal, finished=signal)))
    page.on_show()
    page.run = lambda title, fn, done=None: done(fn(conn, backup._noop, None))
    page.preview()
    assert "Folder not found" in page.details.toPlainText() and "50 of 101" in page.details.toPlainText()
    asked, answer = [], [False, True]
    monkeypatch.setattr(pages_b, "confirm", lambda *a: asked.append(a[2]) or answer.pop(0))
    page.run_btn.click()
    assert len(asked) == 1 and not os.path.exists(tmp / "PhotoVault_Backup" / backup.ARCHIVE)
    page.run_btn.click()
    assert len(asked) == 2 and len(files(tmp / "PhotoVault_Backup" / backup.ARCHIVE)) == 50
    page.deleteLater()
    app.processEvents()
