"""Import from a phone, with a fake adb and generated files only. No test talks to a real phone or looks at a real drive: the
external drives are folders that are said to be on other disks."""
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
import threading
import time

import pytest
from PIL import Image

from photovault.core import (backup, config, db, hashing, importer, journal, lighten, lighter, marks, originals, phone, places,
                             scanner)
from tests import test_lighten as base

T = 1_700_000_000
CAMERA = "DCIM/Camera/"
SERIAL = "SERIAL0123456789"

# Behaves like adb for the few things the app may ask. Any other command is an error, so nothing else can slip in.
FAKE = r'''
import base64, hashlib, json, os, re, sys, time
home, args = sys.argv[1], sys.argv[2:]
cfg = json.load(open(home + "/state.json", encoding="utf-8"))
with open(home + "/log", "a", encoding="utf-8") as f:
    f.write(json.dumps(args) + "\n")

def on_disk(path):  # names Windows can't store are kept in another spelling
    parts = [re.sub(r"[^A-Za-z0-9_-]", lambda m: "%%%X;" % ord(m[0]), x) for x in path.strip("/").split("/")]
    return os.path.join(home, "files", *parts)

def plain(name):
    return re.sub(r"%([0-9A-F]+);", lambda m: chr(int(m[1], 16)), name)

def fault(what):
    """What should go wrong at this call, if anything."""
    n = home + "/count-" + what
    i = int(open(n).read()) + 1 if os.path.exists(n) else 1
    open(n, "w").write(str(i))
    do = next((x["do"] for x in cfg["faults"] if x["on"] == what and x["n"] in (i, 0)), "")
    if do == "hang":
        time.sleep(60)
    return do

def unplug():
    cfg["devices"] = []
    json.dump(cfg, open(home + "/state.json", "w", encoding="utf-8"))
    sys.stderr.write("error: device '%s' not found\n" % serial)
    sys.exit(1)

def look(path):
    p = on_disk(path)
    if not os.path.isfile(p):
        return None
    st = os.stat(p)
    return "%d %d" % (st.st_size, st.st_mtime), hashlib.sha256(open(p, "rb").read()).hexdigest()

if args == ["start-server"]:
    sys.exit(0)
if args == ["devices", "-l"]:
    print("* daemon started successfully\nList of devices attached")
    for d in cfg["devices"]:
        print("%-22s %s product:x model:%s device:x transport_id:1" % (d["serial"], d["state"], d["model"].replace(" ", "_")))
    print()
    sys.exit(0)
assert args[0] == "-s", args
serial, args = args[1], args[2:]
if not any(d["serial"] == serial and d["state"] == "device" for d in cfg["devices"]):
    sys.stderr.write("error: device '%s' not found\n" % serial)
    sys.exit(1)
if args[0] == "pull":
    assert len(args) == 3 and args[1].startswith("/")
    do = fault("pull")
    p = on_disk(args[1])
    if do == "fail" or not os.path.isfile(p):
        sys.stderr.write("adb: error: failed to stat remote object\n")
        sys.exit(1)
    data = open(p, "rb").read()
    if do == "wrong":
        data = data[:-3] + bytes([data[-3] ^ 1]) + data[-2:]
    if do == "short":
        data = data[:-3]
    with open(args[2], "wb") as f:
        half = len(data) // 2
        f.write(data[:half])
        f.flush()
        if do == "unplug":
            unplug()
        if do == "slow":
            time.sleep(4)
        f.write(data[half:])
    if do == "edit":
        with open(p, "ab") as f:
            f.write(b"edited")
    sys.exit(0)
assert args[:2] == ["shell", "-T"] and len(args) == 3, args
what = next(k for k, v in cfg["scripts"].items() if v == args[2])
items = [x.decode() for x in base64.b64decode(sys.stdin.buffer.read()).split(b"\0")[:-1]]
do, out = fault(what), b""
if what == "list":
    root, folders = items[0], items[1:]
    bad = 0
    for d in folders:
        for dp, dns, fns in os.walk(on_disk(root + "/" + d)):
            dns[:] = [x for x in dns if not plain(x).startswith(".")]
            for n in fns:
                if not plain(n).startswith("."):
                    rel = "/".join(plain(x) for x in os.path.relpath(os.path.join(dp, n), os.path.join(home, "files")).split(os.sep))
                    st = os.stat(os.path.join(dp, n))
                    out += b"%d %d.5 /%s\0" % (st.st_size, st.st_mtime, rel.encode())
    out += b"status %d\0" % (do == "unreadable")
    if do == "odd":
        out += b"5 5.0 " + root.encode() + b"/DCIM/\xff\xfe.jpg\0"
    if do == "locked":
        out = b"locked\0"
elif what == "sums":
    for x in items:
        n, _, path = x.partition(":")
        r = look(path)
        if r:
            out += ("%s %s %s\n" % (n, *r)).encode()
elif what == "remove":
    for x in items:
        n, want, sha, trash, path = x.split(":", 4)
        r = "changed"
        if look(path) == (want, sha):
            r = "failed"
            if do != "refuse":
                p = on_disk(path)
                folder, _, name = path.rpartition("/")
                os.rename(p, on_disk("%s/.trashed-%d-%s" % (folder, time.time() + 2592000, name))) if trash == "1" else os.remove(p)
                r = "gone"
        out += ("%s %s\n" % (n, r)).encode()
elif what == "lengths":
    for i, (path, ms) in enumerate(cfg["lengths"].items()):
        out += ("Row: %d _data=%s, duration=%s\n" % (i, path, ms)).encode()
elif what == "sdk":
    out = b"%d\n" % cfg.get("sdk", 36)
elif what == "space":
    out = b"Filesystem 1K-blocks Used Available Use% Mounted on\n/dev/fuse 1000 400 600 40% /storage/emulated\n"
out = base64.b64encode(out + b"\0done\0")
if do in ("unplug", "cut"):
    sys.stdout.write(out[:len(out) // 2].decode())
    sys.stdout.flush()
    if do == "unplug":
        unplug()
    sys.exit(0)
sys.stdout.write(re.sub("(.{76})", r"\1\r\n", out.decode()))
'''


class Env(base.Env):
    def __init__(self, tmp):
        super().__init__(tmp)
        self.lib = tmp / "Photos"
        self.s.library_roots, self.s.backup_sources = [str(self.lib)], [str(self.lib)]
        self.lib.mkdir(exist_ok=True)
        self.home = tmp / "phone"

    def disk(self, path):
        """The folders E and F are two external drives, the rest is this PC."""
        if not os.path.exists(path):
            return None
        p = os.path.normcase(os.path.realpath(path)) + os.sep
        return next((n for n in "EF" if p.startswith(os.path.normcase(str(self.tmp / n)) + os.sep)), "PC")

    def volume(self, path):
        os.stat(path)
        return "volume " + self.disk(path)

    def fakes(self):
        """What a test and a process started by one replace."""
        return [(originals, "disk_of", self.disk), (originals, "plugged_in", lambda p: self.disk(p) in ("E", "F")),
                (originals, "volume_of", self.volume), (lighten, "volume_of", self.volume),
                (phone, "_roots", lambda: [str(self.tmp), *(str(self.tmp / n) for n in "EF" if (self.tmp / n).is_dir())]),
                (phone, "find_adb", lambda s: [sys.executable, "-I", "-S", str(self.home / "adb.py"), str(self.home)]),
                (config, "APP_DIR", self.tmp / "app")]

    def start(self):
        (self.home / "files" / "storage" / "emulated" / "0" / "DCIM").mkdir(parents=True)
        (self.home / "adb.py").write_text(FAKE, encoding="utf-8")
        self.cfg = {"devices": [{"serial": SERIAL, "state": "device", "model": "Test 9"}], "faults": [], "lengths": {},
                    "scripts": {"list": phone._LIST, "sums": phone._SUMS, "remove": phone._REMOVE, "space": phone._SPACE, "sdk": phone._SDK,
                                "lengths": phone._LENGTHS}}
        self.set()

    def set(self, **kw):
        """Change the phone, e.g. faults=[("pull", 1, "unplug")]: the first pull from now on (0: every one)."""
        if "faults" in kw:
            kw["faults"] = [dict(zip(("on", "n", "do"), f)) for f in kw["faults"]]
        self.cfg.update(kw)
        (self.home / "state.json").write_text(json.dumps(self.cfg), encoding="utf-8")
        for f in self.home.glob("count-*"):
            f.unlink()

    def file(self, path):
        parts = [re.sub(r"[^A-Za-z0-9_-]", lambda m: f"%{ord(m[0]):X};", x) for x in path.split("/")]
        return self.home.joinpath("files", "storage", "emulated", "0", *parts)

    def shoot(self, name="a.jpg", data=None, mtime=T, folder=CAMERA, **kw):
        """A new file on the phone. Returns its content."""
        p = self.file(folder + name)
        p.parent.mkdir(parents=True, exist_ok=True)
        if data is None:
            base.photo(str(p), **kw)
        else:
            p.write_bytes(data)
        os.utime(p, (mtime, mtime))
        return p.read_bytes()

    def names(self):
        """Everything on the phone, below its storage."""
        top = self.file("DCIM").parent
        return sorted("/".join(re.sub(r"%([0-9A-F]+);", lambda m: chr(int(m[1], 16)), x) for x in p.relative_to(top).parts)
                      for p in top.rglob("*") if p.is_file())

    def log(self):
        f = self.home / "log"
        return [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []

    def calls(self, what):
        return sum(what in a[2:3] or a[-1:] == [self.cfg["scripts"].get(what)] for a in self.log())

    def target(self, *drives):
        for d in drives:
            (self.tmp / d / "Mine").mkdir(parents=True, exist_ok=True)
            phone.add_target(self.s, str(self.tmp / d / "Mine"))

    def on(self, drive, name="a.jpg"):
        return self.tmp / drive / "Mine" / "Phone" / "Test 9" / "DCIM" / "Camera" / name

    def inbox(self, name="a.jpg", folder=CAMERA):
        return os.path.join(self.s.inbox, "Test 9", *folder.split("/"), name)

    def phone(self):
        return phone.connect(self.s)

    def look(self):
        return phone.look(self.conn, self.s, self.phone())

    def imp(self, **kw):
        return phone.run(self.conn, self.s, self.phone(), **kw)

    def clearable(self):
        return phone.clearable(self.conn, self.s, self.phone())

    def clear(self, ids=None, **kw):
        ids = [x["id"] for x in self.clearable()["items"]] if ids is None else ids
        return phone.clear(self.conn, self.s, self.phone(), ids, **kw)

    def states(self):
        return [r[0] for r in self.conn.execute("SELECT state FROM phone_files ORDER BY id")]

    def stored(self, drive):
        """All files on a drive, whatever their name."""
        return [p for p in (self.tmp / drive).rglob("*") if p.is_file()]

    def tidy(self):
        """Nothing unfinished is left anywhere."""
        q = os.path.join(self.s.quarantine_dir, lighten.STAGE)
        return not os.path.exists(q) and not [p for p in self.tmp.rglob("*.pvtmp")]


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = Env(tmp_path)
    e.start()
    for module, name, fake in e.fakes():
        monkeypatch.setattr(module, name, fake)
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(backup, "RESTORED", str(tmp_path / "_Restored"))
    yield e
    e.conn.close()


def read(p):
    with open(p, "rb") as f:
        return f.read()


def is_lighter(path, raw):
    m = originals.read_marker(str(path))
    return bool(m and m.intact) and m[:2] == (hashing.xxhash.xxh3_128_hexdigest(raw), len(raw)) and os.path.getsize(path) < len(raw)


# ---------- the phone ----------
def test_states(env, monkeypatch):
    s = phone.status(env.s)
    assert (s["state"], s["model"], s["text"]) == ("ready", "Test 9", "") and len(s["phone"]) == 12
    two = [{"serial": x, "state": "device", "model": "Test 9"} for x in (SERIAL, "OTHER")]
    wifi = [{"serial": x, "state": "device", "model": "W"} for x in ("192.168.0.2:5555", "adb-1-x._adb-tls-connect._tcp")]
    for devices, state in (([], "no_phone"), (wifi, "no_phone"), (two, "several"), ([{**two[0], "state": "offline"}], "offline"),
                           ([{**two[0], "state": "unauthorized"}], "unauthorized"),
                           ([two[0], {**two[1], "state": "unauthorized"}], "ready")):
        env.set(devices=devices)
        s = phone.status(env.s)
        assert s["state"] == state and bool(s["text"]) == (state != "ready") and SERIAL not in json.dumps(s)
        if state != "ready":
            with pytest.raises(phone.PhoneError) as e:
                phone.connect(env.s)
            assert e.value.state == state and SERIAL not in str(e.value)
    env.set(devices=two)
    ids = [p["phone"] for p in phone.status(env.s)["phones"]]
    assert len(set(ids)) == 2 and phone.connect(env.s, ids[1]).id == ids[1]
    assert SERIAL not in repr(phone.connect(env.s, ids[0]))
    monkeypatch.setattr(phone, "find_adb", lambda s: None)
    assert phone.status(env.s)["state"] == "no_adb"
    monkeypatch.setattr(phone, "find_adb", lambda s: str(env.tmp / "gone.exe"))
    assert phone.status(env.s)["state"] == "no_adb"


def test_where_adb_is_looked_for(env, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setenv("LOCALAPPDATA", str(env.tmp))
    monkeypatch.setattr(shutil, "which", lambda n: None)
    monkeypatch.setattr(sys, "executable", str(env.tmp / "App" / "PhotoVault.exe"))
    assert phone.find_adb(env.s) is None
    for p in (env.tmp / "App" / "platform-tools" / "adb.exe", env.tmp / "Android" / "Sdk" / "platform-tools" / "adb.exe",
              env.tmp / "mine.exe"):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"")
        env.s.adb_path = str(p) if p.name == "mine.exe" else ""
        assert phone.find_adb(env.s) == str(p)


def test_a_phone_that_does_not_answer(env, monkeypatch):
    env.shoot()
    monkeypatch.setattr(phone.Phone, "SILENT", 1.0)
    env.set(faults=[("pull", 0, "hang")])
    t = time.monotonic()
    r = env.imp()
    assert r["status"] == "stopped: The phone stopped answering" and time.monotonic() - t < 20 and env.tidy()


def test_only_the_chosen_folders_and_nothing_hidden(env):
    env.shoot("a.jpg", b"1")
    for name in (".thumbnails/1.jpg", ".trashed-1700000000-b.jpg", ".pending-1700000000-c.mp4", "Camera/.cache/d.jpg"):
        env.shoot(name, b"2", folder="DCIM/")
    env.shoot("WhatsApp Images/Sent/IMG-20260101-WA0001.jpg", b"3", folder="Android/media/com.whatsapp/WhatsApp/Media/")
    env.shoot("WhatsApp Stickers/s.webp", b"4", folder="Android/media/com.whatsapp/WhatsApp/Media/")
    env.shoot("x.jpg", b"5", folder="Download/")
    env.shoot("note.txt", b"6")
    env.shoot("empty.jpg", b"")
    r = env.look()
    assert sorted(i["name"] for i in r["items"]) == ["IMG-20260101-WA0001.jpg", "a.jpg"] and r["other"] == 2 and r["complete"]
    env.s.phone_folders = ["Download", "../../..", "", "nothing", "/Download/"]
    assert [i["name"] for i in env.look()["items"]] == ["x.jpg"]


@pytest.mark.parametrize("do,state", [("unplug", "no_phone"), ("cut", "silent"), ("locked", "locked")])
def test_half_a_list_is_no_list(env, do, state):
    env.shoot()
    env.set(faults=[("list", 1, do)])
    with pytest.raises(phone.PhoneError) as e:
        env.look()
    assert e.value.state == state and env.states() == []


def test_an_unreadable_folder_and_a_name_nobody_can_use(env):
    env.shoot()
    env.set(faults=[("list", 1, "unreadable"), ("list", 2, "odd")])
    a, b = env.look(), env.look()
    assert (a["complete"], a["odd"], a["files"]) == (False, 0, 1) and (b["complete"], b["odd"], b["files"]) == (True, 1, 1)


def test_suggestions(env):
    shot = env.shoot("Screenshot_20260101-120000.png", b"p" * 50, folder="Pictures/Screenshots/")
    env.shoot("IMG-20260101-WA0001.jpg", b"q" * 60, folder="Android/media/com.whatsapp/WhatsApp/Media/WhatsApp Images/")
    env.shoot("VID-20260101-WA0002.mp4", b"r" * 70, folder="Android/media/com.whatsapp/WhatsApp/Media/WhatsApp Video/")
    for n, name in enumerate(("short.mp4", "long.mp4", "live.mp4", "live.jpg", "normal.jpg")):
        env.shoot(name, b"s" * (80 + n))
    env.set(lengths={f"/storage/emulated/0/{CAMERA}{n}.mp4": ms for n, ms in (("short", 1500), ("long", 9000), ("live", 1500))})
    r = env.look()
    assert {i["name"]: i["suggest"] for i in r["items"]} == {
        "Screenshot_20260101-120000.png": "screenshots", "IMG-20260101-WA0001.jpg": "forwarded", "VID-20260101-WA0002.mp4": "forwarded",
        "short.mp4": "short_videos", "long.mp4": None, "live.mp4": None, "live.jpg": None, "normal.jpg": None}
    one = next(i for i in r["items"] if i["suggest"] == "screenshots")
    assert (one["folder"], one["size"], one["mtime"], one["kind"]) == ("Pictures/Screenshots", len(shot), T, "image")
    assert phone.leave_out(env.conn, [one["id"]]) == 1
    r = env.look()
    assert (r["files"], r["left"]) == (7, 1) and one["id"] not in [i["id"] for i in r["items"]]
    assert phone.leave_out(env.conn, [one["id"]], False) == 1 and env.look()["files"] == 8
    env.set(faults=[("lengths", 0, "cut")])  # only suggestions
    assert env.look()["files"] == 8


# ---------- file names ----------
NAMES = ["a b.jpg", "it's \"quoted\".jpg", "$(touch pwned).jpg", "`touch pwned`.jpg", ";touch pwned;.jpg", "ü 😀 عربي.jpg", "new\nline.jpg",
         "\n.jpg", "-rf.jpg", "*.jpg", "a|b&c>d<e.jpg", "%s%n.jpg", "10:20:30.jpg", "$HOME.jpg", "~.jpg", "#.jpg", "two  spaces .jpg", "tab\t.jpg"]


def test_any_name_makes_the_whole_way(env):
    env.target("E")
    raw = {n: env.shoot(n, f"content {i}".encode() * (i + 1)) for i, n in enumerate([*NAMES, "back\\slash.jpg", "con.jpg", "end. "[:-1] + "jpg"])}
    r = env.imp()
    assert (r["status"], r["copied"], r["skipped"]) == ("ok", len(raw), [])
    assert sorted(read(p) for p in env.stored("E")) == sorted(raw.values())
    assert all(p.parent == env.on("E").parent for p in env.stored("E"))
    c = env.clear()
    assert c["cleared"] == len(raw) and env.names() == sorted(
        n for n in env.names() if re.fullmatch(r"DCIM/Camera/\.trashed-\d+-.+", n, re.S))
    # apart from pull, which needs no shell, no command contains a name
    for a in env.log():
        assert a[:1] in (["start-server"], ["devices"]) or a[2] == "pull" or a[4] in env.cfg["scripts"].values()


def test_names_on_windows():
    for name, there in {"a/b.jpg": r"a\b.jpg", "../../x": r"__\__\x", "a:b?.jpg": "a_b_.jpg", "NUL.jpg": "_NUL.jpg", "a. ": "a__",
                        "x\\..\\y": "x_.._y", "/a": r"_\a", "console.jpg": "console.jpg", "ü😀": "ü😀"}.items():
        assert phone._local(name) == there


def _sh():
    git = shutil.which("git")
    found = [shutil.which("sh")]
    if git:
        top = subprocess.run([git, "--exec-path"], capture_output=True, text=True).stdout.strip()
        found += [os.path.join(top, *[".."] * n, "usr", "bin", "sh.exe") for n in (2, 3)]
    return next((os.path.abspath(p) for p in found if p and os.path.isfile(p)), None)


@pytest.mark.skipif(not _sh(), reason="needs the shell that comes with Git")
def test_the_commands_in_a_real_shell(tmp_path):
    """The other tests only pretend. Here a real shell with real tools runs them, on files with the worst names."""
    sh, work = _sh(), tmp_path / "work"
    work.mkdir()
    env = {**os.environ, "PATH": os.path.dirname(sh) + os.pathsep + os.environ["PATH"]}

    def shell(script, data=b""):
        (tmp_path / "script").write_bytes(script.encode())
        return subprocess.run([sh, (tmp_path / "script").as_posix()], input=data, capture_output=True, cwd=work, env=env, check=True).stdout
    root = shell("pwd").decode().strip() + "/0"
    names = [f"DCIM/Camera/{n}" for n in NAMES] + ["DCIM/.thumbnails/1.jpg", "DCIM/.trashed-1-x.jpg", "DCIM/.hidden/a.jpg", "Other/a.jpg"]
    data = base64.b64encode(b"".join(f"{root}/{n}\0".encode() for n in names))
    shell("base64 -d | xargs -0 sh -c 'for p do mkdir -p \"${p%/*}\"; printf %s \"${p##*/}\" > \"$p\"; touch -d @1700000000 \"$p\"; done' sh",
          data)

    class Direct(phone.Phone):
        def _run(self, what, _t, script, data=b"", **kw):
            assert (what, _t) == ("shell", "-T")
            return shell(script, data), 0

        def state(self):
            return "ready"
    p = Direct("adb", "x", root=root)
    found = {f.path: f for f in p.files(["DCIM", "Pictures"])}
    assert sorted(found) == sorted(f"DCIM/Camera/{n}" for n in NAMES) and p.complete and not p.odd
    assert {f.mtime for f in found.values()} == {T}
    sums = p.checksum([*found.values(), ("DCIM/gone.jpg", 1)])
    want = {f"DCIM/Camera/{n}": phone.Sum(len(n.encode()), T, phone.hashlib.sha256(n.encode()).hexdigest()) for n in NAMES}
    assert sums == want
    assert p.space() > 0
    # what differs in any way stays
    first = found["DCIM/Camera/a b.jpg"]
    good = want[first.path]
    for size, mtime, sha in ((good.size + 1, T, good.sha256), (good.size, T + 1, good.sha256), (good.size, T, "0" * 64)):
        assert p.remove(first.path, size, mtime, sha) == "changed" == p.remove(first.path, size, mtime, sha, trash=False)
    assert p.remove("DCIM/gone.jpg", *good) == "changed" and p.checksum([first]) == {first.path: good}
    for i, (path, s) in enumerate(want.items()):
        assert p.remove(path, *s, trash=i % 2 == 0) == "gone"
        if i < 3:
            assert {f.path for f in p.files(["DCIM"])} == set(list(want)[i + 1:])  # exactly this one
    assert p.files(["DCIM"]) == []
    left = shell(f"cd '{root}/DCIM/Camera' && ls -A | wc -l").split()  # a name with a line break counts twice
    assert int(left[0]) >= (len(NAMES) + 1) // 2 and not list(tmp_path.rglob("*pwned")) and list(work.iterdir()) == [work / "0"]
    p.root = root + "/nothing"
    with pytest.raises(phone.PhoneError) as e:
        p.files(["DCIM"])
    assert e.value.state == "locked"


# ---------- the drives ----------
def test_targets(env):
    env.target("E", "E")
    assert env.s.phone_targets == [{"volume": "volume E", "folder": "Mine", "name": ""}]
    t = phone.targets(env.s)[0]
    assert (t["state"], t["path"], t["disk"]) == ("ready", str(env.tmp / "E" / "Mine"), "E") and t["free"] > 0
    for folder, text in ((env.tmp / "PC", "external"), (env.lib / "x", "library"), (env.tmp / "nothing", "not there")):
        if text != "not there":
            folder.mkdir()
        with pytest.raises(ValueError, match=text):
            phone.add_target(env.s, str(folder))
    env.s.backup_target = str(env.tmp / "E" / "B")
    for folder in ("B/Photos", "B/_Deleted_Archive/x"):
        (env.tmp / "E" / folder).mkdir(parents=True)
        with pytest.raises(ValueError, match="backup"):
            phone.add_target(env.s, str(env.tmp / "E" / folder))
    env.s.backup_target = str(env.tmp / "E" / "Mine" / "Phone")  # chosen later
    assert phone.targets(env.s)[0]["state"] == "refused"


def test_a_drive_is_known_by_its_volume_not_by_its_letter(env, monkeypatch):
    env.target("E")
    env.shoot()
    # another drive has the letter now
    monkeypatch.setattr(originals, "volume_of", lambda p: "volume X" if env.disk(p) == "E" else env.volume(p))
    assert phone.targets(env.s)[0]["state"] == "away"
    r = env.imp()
    assert r["only_here"] == 1 and env.stored("E") == []
    # the right one is there under another letter
    monkeypatch.setattr(originals, "volume_of", lambda p: {"E": "volume X", "F": "volume E"}.get(env.disk(p), "volume PC"))
    (env.tmp / "F").mkdir()
    assert phone.targets(env.s)[0]["path"] == str(env.tmp / "F" / "Mine")
    assert phone.catch_up(env.conn, env.s)["files"] == 1 and env.on("F").exists() and env.stored("E") == []
    # a clone: both say they are the one
    monkeypatch.setattr(originals, "volume_of", lambda p: "volume E" if env.disk(p) in "EF" else "volume PC")
    t = phone.targets(env.s)[0]
    assert (t["state"], t["path"]) == ("twice", None)


def test_known_originals_follow_the_letter(env, monkeypatch):
    env.conn.execute("INSERT INTO originals VALUES ('v', '\\Mine\\a.jpg', 'Q:\\Mine\\a.jpg', 5, 5, 'h')")
    monkeypatch.setattr(phone, "_roots", lambda: ["C:\\"])  # only its name is used
    monkeypatch.setattr(originals, "volume_of", lambda p: "v")
    phone._volumes(env.conn)
    assert env.conn.execute("SELECT path FROM originals").fetchone()[0] == "C:\\Mine\\a.jpg"


def test_a_disk_that_cannot_be_told_is_not_external(env, monkeypatch):
    env.target("E")
    env.shoot()
    for unknown in ("E", "PC"):
        monkeypatch.setattr(originals, "disk_of", lambda p: None if env.disk(p) == unknown else env.disk(p))
        assert phone.targets(env.s)[0]["state"] == "refused"
    assert env.imp()["only_here"] == 1 and env.stored("E") == []


# ---------- the import ----------
def test_original_to_every_drive_and_lighter_copy_here(env):
    env.target("E", "F")
    raw = env.shoot(gps=True)
    big = env.shoot("m.jpg", extra=b"MotionPhoto" + os.urandom(200_000), mtime=T + 60)
    png = env.shoot("s.png", b"no picture", folder="Pictures/Screenshots/")
    seen = []
    scanner.scan(env.s, conn=env.conn)
    r = env.imp(progress=lambda *a: seen.append(a))
    assert (r["status"], r["copied"], r["bytes"], r["lighter"], r["only_here"], r["skipped"]) == \
           ("ok", 3, len(raw) + len(big) + len(png), 2, 0, []) and r["full"] == {"kind of file": 1}
    assert [(d["files"], d["bytes"], d["problem"]) for d in r["drives"]] == [(3, r["bytes"], "")] * 2 and r["later"]["files"] == 0
    for d in "EF":
        assert read(env.on(d)) == raw and read(env.on(d, "m.jpg")) == big and os.path.getmtime(env.on(d)) == T
        assert len(env.stored(d)) == 3
    a, m = env.inbox(), env.inbox("m.jpg")
    assert is_lighter(a, raw) and is_lighter(m, big) and b"MotionPhoto" not in read(m) and os.path.getmtime(a) == T
    assert read(env.inbox("s.png", "Pictures/Screenshots/")) == png and r["after"] == sum(map(os.path.getsize, (a, m))) + len(png)
    with Image.open(a) as im:
        im.load()
    assert env.tidy() and seen[-1][0] <= seen[-1][1]
    # the index is as it would be after a scan, and knows the lighter copies
    before = [tuple(x) for x in env.conn.execute("SELECT path, size, mtime, date_taken, date_src FROM files ORDER BY path")]
    assert scanner.scan(env.s, conn=env.conn)["new_or_changed"] == 0
    assert before == [tuple(x) for x in env.conn.execute("SELECT path, size, mtime, date_taken, date_src FROM files ORDER BY path")]
    assert lighten.summary(env.conn)["files"] == 2 and lighten.plan(env.conn, env.s)["lighter"]["files"] == 2
    assert {x[0] for x in env.conn.execute("SELECT drive FROM lightened")} == {str(env.on("E")), str(env.on("E", "m.jpg"))}
    assert places.place(env.conn, env.row(a)["id"])["city"] == "Lisbon"
    # the originals are found where they are, without reading them again
    assert lighten.index_originals(env.conn, str(env.tmp / "E"))["new"] == 0
    assert env.look()["files"] == 0 and env.look()["known"] == 3
    text = " ".join(str(tuple(x)) for t in ("ops", "phone_files", "meta") for x in env.conn.execute(f"SELECT * FROM {t}"))
    assert SERIAL not in text and SERIAL not in json.dumps(r)


def test_nothing_is_copied_twice(env):
    env.target("E")
    env.shoot()
    env.shoot("sent.jpg", env.file(CAMERA + "a.jpg").read_bytes(), folder="Pictures/", mtime=T + 5)  # the same photo again
    r = env.imp()
    assert (r["copied"], r["known"]) == (1, 1) and env.calls("pull") == 1
    r = env.imp()
    assert (r["copied"], r["known"], r["op"]) == (0, 0, None) and env.calls("pull") == 1
    new = env.shoot(mtime=T + 9)  # edited on the phone: a new photo under the old name
    r = env.imp()
    assert r["copied"] == 1 and read(env.on("E", "a_1.jpg")) == new and len(env.stored("E")) == 2


def test_the_phone_is_only_read(env):
    env.target("E")
    env.shoot()
    env.shoot("b.mp4", b"v" * 100)
    before = {p: (p.stat().st_mtime_ns, read(p)) for p in (env.home / "files").rglob("*") if p.is_file()}
    env.imp()
    env.clearable()
    phone.catch_up(env.conn, env.s)
    env.phone().space()
    assert before == {p: (p.stat().st_mtime_ns, read(p)) for p in (env.home / "files").rglob("*") if p.is_file()}
    assert env.calls("remove") == 0 and env.phone().space() == 600 * 1024


def test_without_a_drive_the_original_is_here_and_goes_to_the_drive_later(env):
    raw = env.shoot()
    env.target("E", "F")
    os.rename(env.tmp / "E", env.tmp / "away E")
    os.rename(env.tmp / "F", env.tmp / "away F")
    r = env.imp()
    assert (r["copied"], r["lighter"], r["only_here"], r["later"]) == (1, 0, 1, None) and read(env.inbox()) == raw
    assert env.clearable()["kept"] == {"no original on an external drive is known": 1}
    assert env.look()["waiting"] == {"files": 1, "bytes": len(raw)}
    # sorted into another folder in the meantime, and the index was made new
    os.makedirs(env.lib / "Life")
    os.rename(env.inbox(), env.lib / "Life" / "a.jpg")
    scanner.scan(env.s, conn=env.conn)
    os.rename(env.tmp / "away E", env.tmp / "E")
    env.set(devices=[])  # needs no phone
    c = phone.catch_up(env.conn, env.s)
    assert (c["status"], c["files"], c["bytes"], c["nowhere"]) == ("ok", 1, len(raw), 0) and read(env.on("E")) == raw
    assert read(env.lib / "Life" / "a.jpg") == raw and phone.waiting(env.conn)["files"] == 0
    assert phone.catch_up(env.conn, env.s)["files"] == 0
    # and from one drive to the other, even if the library only has the lighter copy by now
    assert lighten.run(env.conn, env.s)["lighter"] == 1
    os.rename(env.tmp / "away F", env.tmp / "F")
    assert phone.catch_up(env.conn, env.s)["files"] == 1 and read(env.on("F")) == raw and os.path.getmtime(env.on("F")) == T


def test_catch_up_does_not_copy_a_damaged_file(env):
    raw = env.shoot()
    env.imp()
    env.target("E")
    p = env.inbox()
    with open(p, "r+b") as f:
        f.seek(-5, 2)
        f.write(b"XXXXX")
    os.utime(p, (T, T))
    c = phone.catch_up(env.conn, env.s)
    assert c["files"] == 0 and "not the same" in c["drives"][0]["problem"] and env.stored("E") == [] and len(raw) == os.path.getsize(p)


def test_a_file_on_the_drive_is_never_replaced(env):
    env.target("E")
    raw = env.shoot()
    env.on("E").parent.mkdir(parents=True)
    env.on("E").write_bytes(b"another file")
    env.imp()
    assert read(env.on("E")) == b"another file" and read(env.on("E", "a_1.jpg")) == raw


def test_what_is_here_already_is_not_copied(env):
    """Full copies in the library, lighter ones, and originals that are only on a drive."""
    env.target("E")
    full, light, drive = (env.shoot(f"{n}.jpg", mtime=T + i) for i, n in enumerate("abc"))
    for name, data in (("Old/x.jpg", full), ("Old/y.jpg", light)):
        p = env.lib / name
        p.parent.mkdir(exist_ok=True)
        p.write_bytes(data)
    (env.tmp / "E" / "Old").mkdir()
    (env.tmp / "E" / "Old" / "y.jpg").write_bytes(light)
    (env.tmp / "E" / "Old" / "z.jpg").write_bytes(drive)
    scanner.scan(env.s, conn=env.conn)
    lighten.index_originals(env.conn, str(env.tmp / "E"))
    assert lighten.run(env.conn, env.s)["lighter"] == 1
    env.shoot("new.jpg", mtime=T + 50)
    r = env.look()
    assert ([i["name"] for i in r["items"]], r["known"], r["unsure"]) == (["new.jpg"], 3, 0) and env.calls("pull") == 0
    reads = env.calls("sums")
    env.look()
    assert env.calls("sums") == reads  # remembered
    assert env.imp()["copied"] == 1
    # their originals on the drive count for clearing
    c = env.clearable()
    assert sorted(x["name"] for x in c["items"]) == ["b.jpg", "c.jpg", "new.jpg"]
    assert c["kept"] == {"no original on an external drive is known": 1}


def test_an_original_out_of_reach_is_recognised_after_one_copy(env):
    raw = env.shoot()
    a = env.lib / "x.jpg"
    a.write_bytes(raw)
    (env.tmp / "E" / "x.jpg").write_bytes(raw)
    scanner.scan(env.s, conn=env.conn)
    lighten.index_originals(env.conn, str(env.tmp / "E"))
    assert lighten.run(env.conn, env.s)["lighter"] == 1
    os.rename(env.tmp / "E", env.tmp / "away")
    r = env.look()
    assert (r["files"], r["unsure"]) == (1, 1)
    r = env.imp()
    assert (r["copied"], r["known"]) == (0, 1) and env.states() == ["known"] and env.tidy()
    assert env.look()["files"] == 0 and env.imp()["known"] == 0 and env.calls("pull") == 1


def test_a_full_index_is_not_believed(env):
    raw = env.shoot()
    p = env.lib / "x.jpg"
    p.write_bytes(raw)
    scanner.scan(env.s, conn=env.conn)
    assert env.look()["files"] == 0
    os.remove(p)
    env.conn.execute("UPDATE phone_files SET state='new'")
    assert env.look()["files"] == 1 and env.imp()["copied"] == 1 and read(env.inbox()) == raw


def test_the_user_removed_it_here(env):
    env.shoot()
    env.imp()
    os.remove(env.inbox())
    scanner.scan(env.s, conn=env.conn)
    assert env.look()["files"] == 0


def test_an_original_the_drive_has_lost_is_copied_again(env):
    env.target("E")
    raw = env.shoot()
    env.imp()
    small = read(env.inbox())
    os.remove(env.on("E"))
    assert env.clearable()["files"] == 0
    r = env.imp()
    assert r["copied"] == 1 and read(env.on("E")) == raw and read(env.inbox()) == small
    assert env.conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 1


@pytest.mark.parametrize("library", ["nothing", "lighter copy"])
def test_a_known_original_that_turns_out_damaged_is_copied_again(env, library):
    raw = env.shoot()
    old = env.tmp / "E" / "Old" / "x.jpg"
    old.parent.mkdir()
    old.write_bytes(raw)
    if library != "nothing":
        (env.lib / "x.jpg").write_bytes(raw)
    scanner.scan(env.s, conn=env.conn)
    lighten.index_originals(env.conn, str(env.tmp / "E"))
    assert lighten.run(env.conn, env.s)["lighter"] == (library != "nothing")
    assert env.look()["known"] == 1
    st = old.stat()
    old.write_bytes(raw[:-5] + b"XXXXX")
    os.utime(old, ns=(st.st_atime_ns, st.st_mtime_ns))
    r = env.clear()
    assert r["cleared"] == 0 and "not the same any more" in r["kept"][0][1]
    if library != "nothing":
        assert env.look()["files"] == 0 and env.calls("pull") == 0  # nowhere to put it now
    env.target("E")
    r = env.imp()
    assert (r["copied"], len(env.stored("E"))) == (1, 2) and read(env.on("E")) == raw
    assert env.conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 1 and lighten.summary(env.conn)["files"] == 1
    assert env.clear()["cleared"] == 1


def test_a_lighter_copy_is_no_original(env, monkeypatch):
    """The drive lost the original and refuses it again: nobody may say that this PC has it."""
    env.target("E")
    raw = env.shoot()
    env.imp()
    os.remove(env.on("E"))
    monkeypatch.setattr(phone, "_to_drive", lambda *a, **k: None)
    r = env.imp()
    assert (r["copied"], r["only_here"], r["op"]) == (0, 0, None) and "only a lighter copy" in r["skipped"][0][1]
    assert env.states() == ["copying"] and env.clearable()["files"] == 0
    monkeypatch.undo()
    for owner, name, value in env.fakes():
        monkeypatch.setattr(owner, name, value)
    assert env.imp()["copied"] == 1 and read(env.on("E")) == raw


def test_the_page_says_when_only_the_phone_has_the_original(env):
    env.target("E")
    env.shoot()
    env.imp()
    os.remove(env.on("E"))
    targets, env.s.phone_targets = env.s.phone_targets, []
    assert (env.look()["only_light"], env.look()["files"]) == (1, 0)
    env.s.phone_targets = targets
    assert (env.look()["only_light"], env.look()["files"]) == (0, 1)


@pytest.mark.parametrize("drive", [True, False])
def test_a_first_look_does_not_settle_for_a_lighter_copy(env, drive):
    """This PC has a lighter copy, its original is lost, and this phone was never compared before."""
    raw = env.shoot()
    old = env.tmp / "E" / "x.jpg"
    old.write_bytes(raw)
    (env.lib / "x.jpg").write_bytes(raw)
    scanner.scan(env.s, conn=env.conn)
    lighten.index_originals(env.conn, str(env.tmp / "E"))
    assert lighten.run(env.conn, env.s)["lighter"] == 1
    os.remove(old)
    if drive:
        env.target("E")
    env.look()
    r = env.imp()
    assert (r["known"], r["copied"]) == (0, drive)
    if drive:
        assert read(env.on("E")) == raw and env.clearable()["files"] == 1
        return
    assert "only a lighter copy" in r["skipped"][0][1]
    pulls = env.calls("pull")
    assert (env.look()["only_light"], env.look()["files"]) == (1, 0) and env.clearable()["files"] == 0
    env.imp(ids=[1])
    assert env.calls("pull") == pulls, "once is enough"
    env.target("E")
    assert env.imp()["copied"] == 1 and read(env.on("E")) == raw


def test_cut_off_before_the_end_and_the_drive_is_away_now(env):
    env.target("E")
    env.shoot()
    env.imp()
    env.conn.execute("UPDATE phone_files SET state='copying'")
    (env.tmp / "E").rename(env.tmp / "away")
    pulls = env.calls("pull")
    r = env.imp()
    assert (r["known"], r["skipped"], env.states(), env.calls("pull")) == (1, [], ["known"], pulls)


def test_an_unreadable_folder_is_reported_with_the_clearable_files(env):
    env.target("E")
    env.shoot()
    env.imp()
    assert env.clearable()["complete"]
    env.set(faults=[("list", 0, "unreadable")])
    assert not env.clearable()["complete"]


def test_a_library_file_that_was_overwritten_does_not_count(env):
    raw = env.shoot()
    (env.lib / "x.jpg").write_bytes(raw)
    scanner.scan(env.s, conn=env.conn)
    assert env.look()["known"] == 1
    (env.lib / "x.jpg").write_bytes(b"something else")
    scanner.scan(env.s, conn=env.conn)
    assert env.look()["files"] == 1 and env.imp()["copied"] == 1 and read(env.inbox()) == raw


def test_another_photo_under_the_same_name_is_imported(env):
    env.target("E")
    raw = env.shoot()
    env.imp()
    ids = [x["id"] for x in env.clearable()["items"]]
    other = raw[:-5] + b"XXXXX"
    env.shoot(data=other)  # same path, size and second
    assert env.clear(ids)["kept"] == [(CAMERA + "a.jpg", "it was changed on the phone")]
    assert env.look()["files"] == 1 and env.imp()["copied"] == 1
    assert sorted(read(p) for p in (env.tmp / "E").rglob("a*.jpg")) == sorted([raw, other])
    assert env.clear()["cleared"] == 1


@pytest.mark.parametrize("name", ["a.dng", "a.jpg"])
def test_marks_do_not_reach_another_photo(env, name):
    """Two photos with the same size, taken in the same second. The first one is hidden."""
    env.target("E")
    raw = env.shoot(name)
    p = env.lib / name
    at = raw.index(b"2026:05:10")  # another date inside, both stay good pictures
    p.write_bytes(raw[:at] + b"2026:05:11" + raw[at + 10:])
    os.utime(p, (T, T))
    scanner.scan(env.s, conn=env.conn)
    key = env.conn.execute(f"SELECT {marks.KEY} FROM files").fetchone()[0]
    env.conn.execute("INSERT INTO marks(key, hidden) VALUES (?, 1)", (key,))
    env.conn.commit()
    if name == "a.jpg":  # hidden first, then made lighter
        shutil.copy2(p, env.tmp / "E" / "old.jpg")
        lighten.index_originals(env.conn, str(env.tmp / "E"))
        assert lighten.run(env.conn, env.s)["lighter"] == 1
    assert env.imp()["copied"] == 1
    assert [os.path.normcase(str(x)) for x in env.visible()] == [os.path.normcase(env.inbox(name))]


def test_a_second_disk_inside_the_pc_is_not_external(env, monkeypatch):
    env.target("E", "F")
    env.shoot()
    env.imp()
    assert env.clearable()["items"][0]["disks"] == 2
    monkeypatch.setattr(originals, "plugged_in", lambda p: env.disk(p) == "E")
    assert [t["state"] for t in phone.targets(env.s)] == ["ready", "refused"]
    assert env.clearable()["items"][0]["disks"] == 1


def test_how_the_disk_of_this_pc_is_attached():
    assert originals.plugged_in("nowhere") is False
    assert originals._disk(os.path.abspath(os.sep))[0] == originals.disk_of(os.path.abspath(os.sep))


def test_the_backup_stays_away_from_the_originals(env):
    env.target("E")
    env.shoot()
    env.imp()
    src = env.tmp / "src" / "Phone"
    src.mkdir(parents=True)
    env.s.backup_sources, env.s.backup_target = [str(src)], str(env.tmp / "E" / "Mine")
    env.s.phone_targets[0]["folder"] = os.path.splitdrive(str(env.tmp / "E" / "Mine"))[1].strip(os.sep)  # as on a real drive
    with pytest.MonkeyPatch.context() as m:
        m.setattr(originals, "volume_of", lambda p: "volume E")
        with pytest.raises(RuntimeError, match="originals from the phone"):
            backup.run(env.conn, env.s)
        link = env.tmp / "E" / "Link"
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(env.tmp / "E" / "Mine")], check=True, capture_output=True)
        env.s.backup_target = str(link)
        assert "originals from the phone" in backup.layout_problem(env.s)
        env.s.backup_target = str(env.tmp / "E" / "Backup")
        assert backup.layout_problem(env.s) == ""
    assert env.on("E").exists()


def test_a_copy_in_the_backup_only_counts_while_the_library_has_the_photo(env):
    raw = env.shoot()
    env.s.backup_target = str(env.tmp / "E" / "Backup")
    (env.lib / "x.jpg").write_bytes(raw)
    scanner.scan(env.s, conn=env.conn)
    backup.run(env.conn, env.s)
    lighten.index_originals(env.conn, str(env.tmp / "E"))
    assert env.look()["known"] == 1 and env.clearable()["files"] == 1
    ids = [x["id"] for x in env.clearable()["items"]]
    os.remove(env.lib / "x.jpg")
    scanner.scan(env.s, conn=env.conn)
    assert env.clear(ids)["cleared"] == 0 and env.clearable()["files"] == 0  # the next backup would archive the last copy


def test_an_original_from_an_old_index_is_read_before_a_lighter_copy_relies_on_it(env):
    env.target("E")
    raw = env.shoot()
    env.look()
    old = env.tmp / "E" / "x.jpg"
    old.write_bytes(raw[:-5] + b"XXXXX")
    env.conn.execute("INSERT INTO originals VALUES ('volume E', 'x', ?, ?, ?, ?)",
                     (str(old), len(raw), T, hashing.xxhash.xxh3_128_hexdigest(raw)))
    env.conn.execute("UPDATE phone_files SET state='copying', sha256=?", (phone.hashlib.sha256(raw).hexdigest(),))
    assert env.imp()["copied"] == 1 and read(env.on("E")) == raw


def test_stop_while_comparing(env, monkeypatch):
    raw, stop, real = env.shoot(), threading.Event(), phone._read
    (env.lib / "x.jpg").write_bytes(raw)
    scanner.scan(env.s, conn=env.conn)

    def fn(*a, **k):
        stop.set()
        return real(*a, **k)
    monkeypatch.setattr(phone, "_read", fn)
    assert env.imp(cancel=stop)["status"] == "cancelled" and env.states() == ["new"]
    assert env.look()["files"] == 0


def test_backup_and_folder_import_treat_it_right(env, monkeypatch):
    env.target("E")
    env.s.backup_target = str(env.tmp / "E" / "Backup")
    raw = env.shoot()
    env.imp()
    b = backup.run(env.conn, env.s)
    assert (b["status"], b["copied"], b["archived"]) == ("ok", 1, 0) and read(env.on("E")) == raw
    assert (backup.run(env.conn, env.s)["copied"], backup.verify(env.s, True, conn=env.conn)["different"]) == (0, [])
    card = env.tmp / "card"
    card.mkdir()
    (card / "again.jpg").write_bytes(raw)
    r = importer.import_folder(env.conn, env.s, str(card), "Card")
    assert (r["copied"], r["already"], r["safe_to_delete"]) == (0, 1, True)
    (env.tmp / "E").rename(env.tmp / "away")
    r = importer.import_folder(env.conn, env.s, str(card), "Card")
    assert r["copied"] == 1 and read(os.path.join(r["dest"], "again.jpg")) == raw  # no proof, so it is taken


def test_marks_of_an_earlier_copy_count(env):
    env.target("E")
    raw = env.shoot()
    env.conn.execute("INSERT INTO marks(key, hidden) VALUES (?, 1)", (f"{len(raw)}|{T * 100}",))
    env.imp()
    assert env.visible() == [] and len(read(env.inbox())) < len(raw)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_video(env, monkeypatch):
    env.target("E")
    clip = env.tmp / "clip.mov"
    base._clip(clip)
    raw = env.shoot("v.mov", clip.read_bytes())
    real = lighter._run

    def software(args, cancel=None):  # the same without a certain graphics chip
        if "av1_amf" in args or "hevc_amf" in args:
            i, j = args.index("-c:v"), args.index("-c:a")
            args = [*args[:i], "-c:v", "libx264", "-qp", "35", *args[j:]]
        return real(args, cancel)
    monkeypatch.setattr(lighter, "_run", software)
    r = env.imp()
    assert (r["lighter"], r["full"]) == (1, {}) and read(env.on("E", "v.mov")) == raw and is_lighter(env.inbox("v.mov"), raw)
    row = env.row(env.inbox("v.mov"))
    assert row["date_src"] == "video" and round(places.place(env.conn, row["id"])["lat"], 1) == 38.7


# ---------- what goes wrong ----------
def test_damaged_on_the_way(env):
    env.target("E")
    raw = env.shoot()
    env.shoot("b.jpg", b"b" * 99, mtime=T + 1)
    env.set(faults=[("pull", 1, "wrong")])
    r = env.imp()
    assert r["copied"] == 2 and read(env.on("E")) == raw and env.calls("pull") == 3  # asked again
    env.shoot("c.jpg", b"c" * 99, mtime=T + 2)
    env.shoot("d.jpg", b"d" * 99, mtime=T + 3)
    env.set(faults=[("pull", 1, "wrong"), ("pull", 2, "short")])
    r = env.imp()
    assert r["copied"] == 1 and r["skipped"] == [(CAMERA + "c.jpg", "it arrived damaged twice")] and len(env.stored("E")) == 3
    env.set(faults=[])
    assert env.imp()["copied"] == 1 and env.tidy()


def test_changed_while_it_is_copied(env):
    env.target("E")
    env.shoot("a.jpg", b"a" * 99)
    env.set(faults=[("pull", 1, "edit"), ("pull", 2, "fail")])
    env.shoot("b.jpg", b"b" * 99, mtime=T + 1)
    r = env.imp()
    assert r["copied"] == 1 and [w for _, w in r["skipped"]] == ["it could not be copied from the phone"]  # b
    assert read(env.on("E")) == b"a" * 99  # as it was when it was asked for
    assert env.clear()["kept"] == [] and env.names() == [CAMERA + "a.jpg", CAMERA + "b.jpg"]  # it is another file now
    env.set(faults=[])
    env.shoot("c.jpg", b"c" * 99, mtime=T + 2)
    ids = [i["id"] for i in env.look()["items"] if i["name"] == "c.jpg"]
    env.shoot("c.jpg", b"C" * 99, mtime=T + 3)
    assert env.imp(ids=ids)["skipped"] == [(CAMERA + "c.jpg", "it is not on the phone any more, or was changed")]


@pytest.mark.parametrize("on", ["sums", "pull"])
def test_phone_unplugged(env, on):
    env.target("E")
    raw = [env.shoot(f"{n}.jpg", n.encode() * 99, mtime=T + i) for i, n in enumerate("abc")]
    ids = [i["id"] for i in env.look()["items"]]
    env.set(faults=[(on, 2 if on == "pull" else 1, "unplug")])
    r = env.imp(ids=ids)
    assert r["status"] == "stopped: No phone is connected" and r["copied"] == (on == "pull") and env.tidy()
    assert len(env.stored("E")) == r["copied"] and SERIAL not in json.dumps(r)
    env.set(faults=[], devices=[{"serial": SERIAL, "state": "device", "model": "Test 9"}])
    assert env.imp()["copied"] == 3 - r["copied"] and sorted(read(p) for p in env.stored("E")) == raw


@pytest.mark.parametrize("on", ["sums", "pull"])
def test_goes_on_by_itself_when_the_phone_is_back(env, on):
    env.target("E")
    raw = [env.shoot(f"{n}.jpg", n.encode() * 99, mtime=T + i) for i, n in enumerate("abc")]
    other = {"serial": "ANOTHER", "state": "device", "model": "Test 9"}
    mine = {"serial": SERIAL, "state": "device", "model": "Test 9"}
    env.set(faults=[(on, 2 if on == "pull" else 1, "unplug")])
    said = []

    def progress(done, total, text=""):
        if "goes on by itself" not in text:
            return
        said.append(text)  # first another phone, then the right one still locked, then ready
        env.set(faults=[], devices=[[other], [{**mine, "state": "unauthorized"}], [other, mine]][min(len(said), 3) - 1])
    r = phone.run_on(env.conn, env.s, env.phone(), progress=progress)
    assert (r["status"], r["lost"], r["copied"], r["skipped"]) == ("ok", None, 3, []) and len(said) == 3, (r, said)
    assert "disconnected" in said[1] and "Unlock it" in said[2] and SERIAL not in json.dumps([r, said])
    assert sorted(read(p) for p in env.stored("E")) == raw and [d["files"] for d in r["drives"]] == [3] and env.tidy()
    assert not any(a[:2] == ["-s", "ANOTHER"] for a in env.log())


def test_a_file_that_failed_is_reported_although_an_older_version_is_here(env):
    env.target("E")
    env.shoot("a.jpg", b"old" * 99)
    assert phone.run_on(env.conn, env.s, env.phone())["copied"] == 1
    env.shoot("a.jpg", b"edited" * 99, mtime=T + 9)
    env.set(faults=[("pull", 0, "wrong")])
    r = phone.run_on(env.conn, env.s, env.phone())
    assert r["copied"] == 0 and [p for p, _ in r["skipped"]] == [CAMERA + "a.jpg"] and len(r["missed"]) == 1


def test_a_restarted_phone_has_to_be_unlocked_first(env):
    env.target("E", "F")
    for i, n in enumerate("abc"):
        env.shoot(f"{n}.jpg", n.encode() * 99, mtime=T + i)
    ids = [i["id"] for i in env.look()["items"]]
    env.set(faults=[("list", 1, "locked")])  # locked before the first file
    said = []

    def progress(done, total, text=""):
        if "goes on by itself" in text:
            said.append(text)
            env.set(faults=[], devices=[{"serial": SERIAL, "state": "device", "model": "Test 9"}])
            if len(said) == 1:  # adb is back before the phone is unlocked, and a drive was taken away
                env.set(faults=[("list", 1, "locked")])
                os.rename(env.tmp / "F", env.tmp / "away")
        elif text.startswith("Copying from the phone 2/3"):
            env.set(faults=[("pull", 1, "unplug")])
    r = phone.run_on(env.conn, env.s, env.phone(), ids=ids, progress=progress)
    assert (r["status"], r["copied"], r["skipped"]) == ("ok", 3, []), (r, said)
    assert len(said) == 2 and "disconnected" in said[0] and "Unlock the phone once" in said[1]
    assert {os.path.basename(os.path.dirname(d["path"])): d["problem"] for d in r["drives"]} == {"E": "", "F": phone.GONE} and len(env.stored("E")) == 3


def test_an_error_after_the_phone_is_back_keeps_what_was_counted(env, monkeypatch):
    env.target("E")
    for i, n in enumerate("abc"):
        env.shoot(f"{n}.jpg", n.encode() * 99, mtime=T + i)
    ids = [i["id"] for i in env.look()["items"]]
    env.set(faults=[("pull", 2, "unplug")])

    def broken(*a):
        raise OSError("the drive is gone")

    def progress(done, total, text=""):
        if "goes on by itself" in text:
            env.set(faults=[], devices=[{"serial": SERIAL, "state": "device", "model": "Test 9"}])
            monkeypatch.setattr(phone, "_goals", broken)
    r = phone.run_on(env.conn, env.s, env.phone(), ids=ids, progress=progress)
    assert (r["status"], r["copied"], r["lost"]) == ("stopped: the drive is gone", 1, None) and env.tidy()


def test_restarted_between_two_checks(env, monkeypatch):
    env.target("E")
    env.shoot("a.jpg")
    ids = [i["id"] for i in env.look()["items"]]
    real, said = phone.Phone.checksum, []

    def nothing(*a, **kw):  # the storage of a locked phone looks empty
        monkeypatch.setattr(phone.Phone, "checksum", real)
        env.set(faults=[("list", 1, "locked")])
        return {}
    monkeypatch.setattr(phone.Phone, "checksum", nothing)
    r = phone.run_on(env.conn, env.s, env.phone(), ids=ids, progress=lambda d, t, x="": said.append(x))
    assert (r["status"], r["copied"], r["skipped"]) == ("ok", 1, [])


def test_does_not_wait_for_ever(env, monkeypatch):
    env.target("E")
    env.shoot("a.jpg")
    env.set(faults=[("sums", 1, "unplug")])
    device = env.phone()
    r = phone.run_on(env.conn, env.s, device, wait=0)
    assert r["status"] == "stopped: No phone is connected" and r["copied"] == 0 and env.tidy()
    stop = threading.Event()  # Stop while it waits
    r = phone.run_on(env.conn, env.s, device, progress=lambda d, t, x="": "by itself" in x and stop.set(), cancel=stop)
    assert r["status"] == "cancelled" and env.tidy()
    env.set(faults=[], devices=[{"serial": SERIAL, "state": "device", "model": "Test 9"}])
    tries = []

    def silent(*a, **kw):  # there, but it never answers
        tries.append(1)
        raise phone.PhoneError("silent")
    monkeypatch.setattr(phone.Phone, "checksum", silent)
    r = phone.run_on(env.conn, env.s, device)
    assert r["status"] == "stopped: The phone stopped answering" and r["copied"] == 0 and 1 < len(tries) < 12


@pytest.mark.parametrize("both", [False, True])
def test_drive_unplugged_in_the_middle(env, monkeypatch, both):
    env.target("E", "F") if both else env.target("E")
    raw = [env.shoot(f"{n}.jpg", mtime=T + i) for i, n in enumerate("abc")]
    real, calls = phone._read, []

    def unplug(path, *a, **k):
        if os.path.basename(path) == phone.TEMP and str(env.tmp / "E") in path:
            calls.append(1)
            if len(calls) == 2:
                os.rename(env.tmp / "E", env.tmp / "away")
        return real(path, *a, **k)
    monkeypatch.setattr(phone, "_read", unplug)
    r = env.imp()
    assert (r["status"], r["copied"], r["lighter"], r["only_here"]) == ("ok", 3, 3 if both else 1, 0 if both else 2)
    assert r["drives"][0]["problem"] == "disconnected" and r["drives"][0]["files"] == 1 and read(env.inbox("c.jpg"))[-9:]
    os.rename(env.tmp / "away", env.tmp / "E")
    assert [p.name for p in env.stored("E")].count(phone.TEMP) == 1  # half a file, never under a real name
    c = phone.catch_up(env.conn, env.s)
    assert c["files"] == 2 and [read(env.on("E", f"{n}.jpg")) for n in "abc"] == raw and len(env.stored("E")) == 3


def test_a_drive_that_writes_wrong_bytes(env, monkeypatch):
    env.target("E")
    raw, real = env.shoot(), phone._flush

    def flush(path):
        if path.endswith(phone.TEMP):
            with open(path, "r+b") as f:
                f.write(b"XX")
        real(path)
    monkeypatch.setattr(phone, "_flush", flush)
    r = env.imp()
    assert env.stored("E") == [] and "not the same" in r["drives"][0]["problem"]
    assert r["only_here"] == 1 and read(env.inbox()) == raw and env.clearable()["files"] == 0


def test_space(env, monkeypatch):
    env.target("E")
    env.shoot("a.jpg", b"a" * 1000)
    env.shoot("b.jpg", b"b" * 1000, mtime=T + 1)
    free, usage = {"E": 1 << 40, "PC": 1 << 40}, type(shutil.disk_usage(env.tmp))
    monkeypatch.setattr(shutil, "disk_usage", lambda p: usage(0, 0, free[env.disk(p)]))
    free["E"] = phone.RESERVE + 1500
    r = env.look()
    assert (r["targets"][0]["fits"], r["pc"]["fits"]) == (False, True)
    assert env.imp()["status"].startswith("stopped: There is not enough free space on the drive") and env.calls("pull") == 0
    real = phone._place

    def place(*a):
        free["E"] -= 1000
        return real(*a)
    monkeypatch.setattr(phone, "_place", place)
    r = env.imp(partly=True)
    assert (r["copied"], r["only_here"], r["drives"][0]["problem"]) == (2, 1, "full") and read(env.inbox("b.jpg")) == b"b" * 1000
    free.update(E=1 << 40, PC=phone.RESERVE + 1500)
    assert phone.catch_up(env.conn, env.s)["files"] == 1  # needs no space here
    env.shoot("c.jpg", b"c" * 1000, mtime=T + 2)
    assert not env.look()["pc"]["fits"]
    for partly in (False, True):
        r = env.imp(partly=partly)
        assert r["status"].startswith("stopped: There is not enough free space on this PC") and r["copied"] == 0
    os.rename(env.tmp / "E", env.tmp / "away")  # without a drive one copy is enough
    assert env.imp()["copied"] == 1


def test_full_disk_while_writing(env, monkeypatch):
    env.target("E")
    raw, real = env.shoot(), journal.safe_move

    def full(*a):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(journal, "safe_move", full)
    r = env.imp()
    assert r["status"] == "stopped: The disk of this PC is full" and read(env.on("E")) == raw and env.states() == ["copying"] and env.tidy()
    monkeypatch.setattr(journal, "safe_move", real)
    assert env.look()["files"] == 1 and env.imp()["copied"] == 1 and len(env.stored("E")) == 1 and is_lighter(env.inbox(), raw)


@pytest.mark.parametrize("where", ["look", "pull", "drive", "lighter"])
def test_stop(env, monkeypatch, where):
    env.target("E")
    raw, stop = env.shoot(), threading.Event()
    module, name = {"look": (phone, "_refresh"), "pull": (phone.Phone, "pull"), "drive": (phone, "_place"), "lighter": (lighter, "shrink")}[where]
    real = getattr(module, name)

    def fn(*a, **k):
        stop.set()
        return real(*a, **k)
    monkeypatch.setattr(module, name, fn)
    r = env.imp(cancel=stop)
    assert (r["status"], r["copied"]) == ("cancelled", 0) and env.tidy() and not os.path.exists(env.inbox())
    assert all(read(p) == raw for p in env.stored("E"))
    monkeypatch.setattr(module, name, real)
    assert env.imp()["copied"] == 1 and len(env.stored("E")) == 1 and is_lighter(env.inbox(), raw)


CRASH = """
    import os, sys
    from pathlib import Path
    from tests import test_phone as t
    from photovault.core import journal, lighter, phone, scanner
    env, point = t.Env(Path(sys.argv[1])), sys.argv[2]
    for module, name, fake in env.fakes():
        setattr(module, name, fake)
    env.s.phone_targets = [{"volume": "volume " + d, "folder": "Mine", "name": ""} for d in sys.argv[3]]
    def crash(module, name, before, when=lambda *a: True):
        real = getattr(module, name)
        def fn(*a, **k):
            if before and when(*a):
                os._exit(7)
            r = real(*a, **k)
            if when(*a):
                os._exit(7)
            return r
        setattr(module, name, fn)
    crash(*{"arrived": (phone.Phone, "pull", False), "before the drive": (phone, "_place", True),
            "half on the drive": (phone, "_flush", True, lambda p: p.endswith(phone.TEMP)),
            "before its name": (os, "rename", True), "on the drive": (phone, "_place", False), "noted": (lighter, "shrink", True),
            "made lighter": (lighter, "shrink", False), "before the library": (journal, "safe_move", True),
            "in the library": (journal, "safe_move", False), "indexed": (scanner, "index_paths", False),
            "nearly done": (phone.lighten, "remember_place", False)}.get(point) or (None,))
    phone.run(env.conn, env.s, env.phone())
    os._exit(1)
"""


@pytest.mark.parametrize("point,drives", [
    ("arrived", "E"), ("before the drive", "E"), ("half on the drive", "E"), ("before its name", "E"), ("on the drive", "EF"),
    ("noted", "E"), ("made lighter", "E"), ("before the library", "E"), ("in the library", "E"), ("indexed", "E"), ("nearly done", "E"),
    ("before the library", ""), ("in the library", "")])
def test_crash_at_any_point(env, point, drives):
    env.target(*drives)
    raw = env.shoot()
    out = subprocess.run([sys.executable, "-c", textwrap.dedent(CRASH), str(env.tmp), point, drives],
                         cwd=os.path.dirname(os.path.dirname(__file__)), capture_output=True, text=True)
    assert out.returncode == 7, out.stderr

    def whole():
        for d in "EF":
            assert all(read(p) == raw for p in env.stored(d) if p.name != phone.TEMP) if (env.tmp / d).exists() else True
        found = [p for p in env.lib.rglob("*") if p.is_file()]
        assert all(is_lighter(p, raw) or read(p) == raw for p in found)
        return len(found)
    whole()
    assert env.clearable()["files"] == 0  # not finished, so nothing may go
    scanner.scan(env.s, conn=env.conn)  # the app looks for new photos before the phone is used again
    r = env.imp()
    assert (r["status"], r["copied"], r["skipped"]) == ("ok", 1, []) and env.states() == ["done"]
    assert whole() == 1 and [len(env.stored(d)) for d in drives] == [1] * len(drives) and env.tidy()
    assert [x[0] for x in env.conn.execute("SELECT path FROM files")] == [env.inbox()]
    assert lighten.summary(env.conn)["files"] == bool(drives) and is_lighter(env.inbox(), raw) == bool(drives)
    assert env.imp()["copied"] == 0 and env.clear()["cleared"] == bool(drives)


def test_killed_while_the_phone_sends(env):
    env.target("E")
    raw = env.shoot()
    env.set(faults=[("pull", 1, "slow")])
    p = subprocess.Popen([sys.executable, "-c", textwrap.dedent(CRASH).replace("crash(*{", "0 and crash(*{"), str(env.tmp), "", "E"],
                         cwd=os.path.dirname(os.path.dirname(__file__)))
    stage = env.tmp / "_Q" / lighten.STAGE / "phone"
    for _ in range(200):
        if any(x.stat().st_size for x in stage.glob("*")):
            break
        time.sleep(0.05)
    p.kill()
    p.wait()
    assert env.stored("E") == [] and not os.path.exists(env.inbox())
    assert [x.stat().st_size < len(raw) for x in stage.glob("*")] == [True]
    env.set(faults=[])
    assert env.imp()["copied"] == 1 and read(env.on("E")) == raw  # although the first adb may still be writing
    for _ in range(100):
        phone._stage(env.s, clean=True)
        if env.tidy():
            break
        time.sleep(0.1)
    assert env.tidy()


# ---------- clearing the phone ----------
def test_clear(env):
    env.target("E", "F")
    env.shoot()
    env.shoot("b.jpg", b"b" * 99, mtime=T + 1)
    env.imp()
    os.remove(env.on("F", "b.jpg"))
    env.shoot("new.jpg", b"n" * 99, mtime=T + 2)
    c = env.clearable()
    assert [(x["name"], x["disks"], x["away"]) for x in c["items"]] == [("a.jpg", 2, 0), ("b.jpg", 1, 0)]
    assert (c["files"], c["two"], c["kept"]) == (2, 1, {"not copied yet": 1})
    ids = [x["id"] for x in c["items"]]
    r = env.clear(ids, disks=2)
    assert (r["cleared"], r["items"]) == (1, [{"id": ids[0], "disks": 2}])
    assert r["kept"] == [(CAMERA + "b.jpg", "no original could be read on 2 external disks")]
    names = env.names()
    assert len(names) == 3 and re.fullmatch(r"DCIM/Camera/\.trashed-(\d+)-a\.jpg", names[0]) and names[1:] == [CAMERA + "b.jpg", CAMERA + "new.jpg"]
    assert abs(int(names[0].split("-")[1]) - time.time() - 30 * 86400) < 60
    r = env.clear(trash=False)
    assert (r["cleared"], r["bytes"]) == (1, 99) and len(env.names()) == 2
    assert env.look()["files"] == 1 and env.clearable()["files"] == 0
    # brought back from the trash: it can be cleared again and is not imported again
    os.rename(env.file(names[0]), env.file(CAMERA + "a.jpg"))
    assert env.look()["files"] == 1 and env.clearable()["files"] == 1


def test_clear_takes_only_what_was_offered(env):
    env.target("E")
    env.shoot()
    env.imp()
    i = env.conn.execute("SELECT id FROM phone_files").fetchone()[0]
    for ids in ([i], [i + 5]):
        with pytest.raises(ValueError, match="last list"):
            env.clear(ids)
    assert env.clear([])["cleared"] == 0 and len(env.clearable()["items"]) == 1
    env.set(devices=[{"serial": "OTHER", "state": "device", "model": "Test 9"}])  # another phone with the same photo
    with pytest.raises(ValueError):
        env.clear([i])
    assert env.calls("remove") == 0 and env.names() == [CAMERA + "a.jpg"]


@pytest.mark.parametrize("case,why", [
    ("damaged", "the original on the drive is not the same any more"), ("gone", "the original on the drive could not be read"),
    ("lighter copy", "the original on the drive could not be read"), ("unplugged", "the original on the drive could not be read"),
    ("same disk", "the original on the drive could not be read"), ("unknown disk", "the original on the drive could not be read"),
    ("edited", "it was changed on the phone"), ("only another time", "it was changed on the phone"),
    ("other content", "it was changed on the phone"), ("refused", "the phone did not allow it")])
def test_nothing_is_removed_without_proof(env, monkeypatch, case, why):
    env.target("E")
    raw = env.shoot()
    env.imp()
    ids = [x["id"] for x in env.clearable()["items"]]
    assert len(ids) == 1
    p, there = env.file(CAMERA + "a.jpg"), env.on("E")
    other = raw[:-5] + b"XXXXX"
    if case == "damaged":
        there.write_bytes(other)
        os.utime(there, (T, T))
    elif case == "gone":
        os.remove(there)
    elif case == "lighter copy":
        shutil.copy2(env.inbox(), there)
    elif case == "unplugged":
        os.rename(env.tmp / "E", env.tmp / "away")
    elif case == "same disk":
        monkeypatch.setattr(originals, "disk_of", lambda x: "PC")
    elif case == "unknown disk":
        monkeypatch.setattr(originals, "disk_of", lambda x: None if env.disk(x) == "E" else env.disk(x))
    elif case == "edited":
        p.write_bytes(raw + b"x")
    elif case == "only another time":
        os.utime(p, (T + 1, T + 1))
    elif case == "other content":
        p.write_bytes(other)
        os.utime(p, (T, T))
    elif case == "refused":
        env.set(faults=[("remove", 0, "refuse")])
    now = read(p)
    r = env.clear(ids)
    assert (r["cleared"], r["kept"], r["op"]) == (0, [(CAMERA + "a.jpg", why)], None)
    assert env.names() == [CAMERA + "a.jpg"] and read(p) == now
    assert env.calls("remove") == (case in ("edited", "only another time", "other content", "refused"))


@pytest.mark.parametrize("sdk", [29, 0])
def test_no_trash_before_android_11(env, sdk):
    env.target("E")
    env.shoot()
    env.imp()
    env.set(sdk=sdk)
    with pytest.raises(ValueError, match="no trash"):
        env.clear()
    assert env.names() == [CAMERA + "a.jpg"] and env.calls("remove") == 0


def test_a_photo_only_on_this_pc_is_never_offered(env):
    env.shoot()
    env.imp()
    # the index claims that the lighter copy and the library file are originals
    p = env.inbox()
    env.conn.execute("INSERT INTO originals VALUES ('volume PC', 'x', ?, ?, ?, ?)", (p, os.path.getsize(p), T, hashing.full_hash(p)))
    assert env.clearable()["files"] == 0


def test_unplugged_while_clearing(env):
    env.target("E")
    for i, n in enumerate("abc"):
        env.shoot(f"{n}.jpg", n.encode() * 99, mtime=T + i)
    env.imp()
    ids = [x["id"] for x in env.clearable()["items"]]
    env.set(faults=[("remove", 2, "unplug")])  # it was removed, but nobody heard of it
    r = env.clear(ids)
    assert (r["status"], r["cleared"]) == ("stopped: No phone is connected", 1)
    env.set(faults=[], devices=[{"serial": SERIAL, "state": "device", "model": "Test 9"}])
    assert [x["name"] for x in env.clearable()["items"]] == ["c.jpg"] and env.look()["files"] == 0


def test_stop_while_clearing(env, monkeypatch):
    env.target("E")
    for i, n in enumerate("ab"):
        env.shoot(f"{n}.jpg", n.encode() * 99, mtime=T + i)
    env.imp()
    ids, stop, real = [x["id"] for x in env.clearable()["items"]], threading.Event(), phone.Phone.remove

    def remove(*a, **k):
        try:
            assert len(a) == 6 and not k  # it does not get the Stop, the phone would go on anyway
            return real(*a)
        finally:
            stop.set()
    monkeypatch.setattr(phone.Phone, "remove", remove)
    r = env.clear(ids, cancel=stop)
    assert (r["status"], r["cleared"]) == ("cancelled", 1) and CAMERA + "b.jpg" in env.names()


def test_settings_survive(env):
    env.target("E")
    env.s.save()
    s = config.Settings.load()
    assert s.phone_targets == env.s.phone_targets and s.phone_folders == config.PHONE_FOLDERS and s.adb_path == ""
