"""Photos and videos from an Android phone: originals to the external drives, lighter copies to the library on this PC.

look() lists what is new, run() copies it, catch_up() brings originals to a drive that was not connected at the time,
clearable() and clear() free space on the phone. Everything that takes a connection runs as a job (core/joblock.py).

The phone is only read, except by clear(). It removes a file only after an original on an external disk was read again and has
the checksum the phone calculates for its own file in the very command that removes it. Unknown always means no.

One new file at a time, and stopping anywhere leaves no half file under a final name:
    1. it is copied into the staging folder and compared with the phone's checksum
    2. its row says `copying`, so the next run goes on with it
    3. each connected drive gets it under a temporary name; read back past the cache and equal, it gets its real name
    4. the library gets the lighter copy, or the whole original if no drive has it
    5. its row says `done`
File names never are part of a command: the phone's shell gets them as data (Base64, then `xargs -0`)."""
import base64
import binascii
import collections
import contextlib
import ctypes
import hashlib
import itertools
import mmap
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

from . import backup, config, dates, db, hashing, journal, junk, lighten, lighter, marks, originals, scanner
from .edits import _patient
from .lighten import RESERVE, _check, _full, _noop, _Skip, _Stop
from .originals import STORE, key_of, stat_of

STORAGE = "/storage/emulated/0"
TEMP = "photovault-copy.pvtmp"  # the one unfinished file there can be on a drive, directly in STORE
BATCH_FILES, BATCH_BYTES = 50, 1 << 30  # for one question about checksums
STATES = {
    "no_adb": "The Android tools (adb) were not found on this PC",
    "no_phone": "No phone is connected",
    "unauthorized": "The phone is connected. Unlock it and allow USB debugging",
    "several": "Several phones are connected. Choose one",
    "offline": "The phone does not answer. Unplug it and plug it in again",
    "locked": "Unlock the phone once, its photos can't be read yet",
    "silent": "The phone stopped answering",
}
GONE, FULL = "disconnected", "full"
FROM_PC = "From this PC"  # folder in STORE for originals that did not come from a phone or Google
WAIT = 1800.0  # seconds to wait for a phone that dropped off in the middle
NO_DRIVE = "no drive took the original, and this PC has only a lighter copy"

# ---------- commands for the phone ----------
# Constants: whatever differs comes through stdin. The last word proves that nothing was cut off.
_IN, _OUT = "{ base64 -d | xargs -0 ", r'; printf "\0done\0"; } 2>/dev/null | base64'
_DONE = b"\0done\0"
_LIST = _IN + r"""sh -c 'r=$1; shift; [ -d "$r/DCIM" ] || [ -d "$r/Android" ] || { printf "locked\0"; exit; }; n=0; """ \
    r"""for d do [ -d "$r/$d" ] || continue; find "$r/$d" -name ".*" -prune -o -type f -printf "%s %T@ %p\0" || n=1; """ \
    r"""done; printf "status %s\0" $n' sh""" + _OUT
_SUMS = _IN + r"""sh -c 'for f do p=${f#*:}; [ -f "$p" ] && s=$(stat -c "%s %Y" "$p") && h=$(sha256sum < "$p") && """ \
    r"""[ "$s" = "$(stat -c "%s %Y" "$p")" ] && echo "${f%%:*} $s ${h%% *}"; done' sh""" + _OUT
# number:size time:checksum:trash:path. Checks and removes in one go; the trash is Android's own (a file name it knows).
_REMOVE = _IN + r"""sh -c 'for f do i=${f%%:*}; f=${f#*:}; w=${f%%:*}; f=${f#*:}; c=${f%%:*}; f=${f#*:}; t=${f%%:*}; """ \
    r"""p=${f#*:}; r=changed; if [ -f "$p" ] && h=$(sha256sum < "$p") && [ "${h%% *}" = "$c" ] && """ \
    r"""[ "$(stat -c "%s %Y" "$p")" = "$w" ]; then r=failed; if [ "$t" = 1 ]; then """ \
    r"""q="${p%/*}/.trashed-$(($(date +%s) + 2592000))-${p##*/}"; [ -e "$q" ] || mv -n "$p" "$q"; """ \
    r"""[ -f "$q" ] && [ ! -e "$p" ] && r=gone; else rm -f "$p"; [ -e "$p" ] || r=gone; fi; fi; echo "$i $r"; done' sh""" + _OUT
_SPACE = _IN + "df -k" + _OUT
_SDK = "{ getprop ro.build.version.sdk" + _OUT
HAS_TRASH = 30  # Android 11. Before that a .trashed- file would only be hidden, and nothing would ever empty it
_LENGTHS = "{ content query --uri content://media/external/video/media --projection _data:duration" + _OUT


class PhoneError(RuntimeError):
    """The phone can't be used now. `state` is one of STATES."""

    def __init__(self, state):
        super().__init__(STATES[state])
        self.state = state


File = collections.namedtuple("File", "path size mtime")  # path below the storage, time in whole seconds
Sum = collections.namedtuple("Sum", "size mtime sha256")


def _call(args, data=b"", limit=60.0, cancel=None, alive=None) -> tuple:
    """(exit code, output). Ends the program when cancelled, and after `limit` seconds without a sign of life."""
    with tempfile.TemporaryFile() as f:  # a pipe could block for ever when nobody reads it
        f.write(data)
        f.seek(0)
        p = subprocess.Popen(args, stdin=f, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=lighter._NO_WINDOW)
        last = time.monotonic()
        try:
            while True:
                try:
                    out = p.communicate(timeout=0.2)[0]
                    return out, p.returncode
                except subprocess.TimeoutExpired:
                    _check(cancel)
                    if alive and alive():
                        last = time.monotonic()
                    if time.monotonic() - last > limit:
                        raise PhoneError("silent") from None
        finally:
            if p.poll() is None:
                p.kill()
                p.communicate()


class Phone:
    """One phone over adb. Only remove() changes anything on it."""
    SILENT = 60.0  # seconds without any progress

    def __init__(self, adb, serial, model="", root=STORAGE):
        self._adb = [adb] if isinstance(adb, str) else list(adb)
        self._serial, self.model, self.root = serial, model or "Phone", root
        self.id = hashlib.sha256(f"photovault phone {serial}".encode()).hexdigest()[:12]
        self.complete, self.odd = True, 0  # of the last files(): was every folder readable, names that can't be used

    def __repr__(self):
        return f"<Phone {self.id}>"  # never the serial number

    @classmethod
    def devices(cls, adb) -> list:
        """[(Phone, "ready", "unauthorized" or "offline")], only what is connected by cable."""
        adb = [adb] if isinstance(adb, str) else list(adb)
        env = {**os.environ, "ADB_MDNS_AUTO_CONNECT": "0"}  # it should not look for phones in the network
        try:
            # On its own and without pipes: the server stays, and would keep them open
            subprocess.run([*adb, "start-server"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=30, env=env, creationflags=lighter._NO_WINDOW)
            out, code = _call([*adb, "devices", "-l"], limit=20)
        except subprocess.TimeoutExpired:
            raise PhoneError("silent") from None
        except OSError:
            raise PhoneError("no_adb") from None
        found = []
        for line in out.decode("utf-8", "replace").partition("List of devices attached")[2].splitlines():
            serial, _, rest = line.strip().partition(" ")
            words = rest.split()
            if not words or ":" in serial or "._tcp" in serial:
                continue
            model = next((w[6:].replace("_", " ") for w in words if w.startswith("model:")), "")
            state = {"device": "ready", "unauthorized": "unauthorized", "authorizing": "unauthorized"}.get(words[0], "offline")
            found.append((cls(adb, serial, model), state))
        return found

    def state(self) -> str:
        """ "ready", or why not (see STATES)."""
        return next((s for p, s in self.devices(self._adb) if p.id == self.id), "no_phone")

    def _run(self, *args, **kw):
        return _call([*self._adb, "-s", self._serial, *args], **kw)

    def _failed(self) -> PhoneError:
        s = self.state()
        return PhoneError("silent" if s == "ready" else s)

    def _shell(self, script, items=(), limit=60.0, cancel=None) -> bytes:
        """Output of one of the commands above. Raises PhoneError if it did not arrive in full."""
        if any("\0" in i for i in items):
            raise ValueError("That is no file name")
        data = base64.b64encode(b"".join(i.encode() + b"\0" for i in items)) + b"\n"
        out, _ = self._run("shell", "-T", script, data=data, limit=limit, cancel=cancel)
        try:
            out = base64.b64decode(re.sub(rb"[^A-Za-z0-9+/=]", b"", out))
        except binascii.Error:
            out = b""
        if not out.endswith(_DONE):
            raise self._failed()
        return out[:-len(_DONE)]

    def _at(self, path) -> str:
        if ".." in path.split("/"):
            raise ValueError("That is no file name")
        return f"{self.root}/{path}"

    def files(self, folders, cancel=None) -> list:
        """[File] in these folders. Left out: everything hidden, so also thumbnails, trash and unfinished files."""
        folders = ["/".join(x for x in f.replace("\\", "/").split("/") if x not in ("", ".", "..")) for f in folders]
        records = self._shell(_LIST, [self.root, *dict.fromkeys(f for f in folders if f)], 600, cancel).split(b"\0")
        if records[0] == b"locked":
            raise PhoneError("locked")
        found, self.odd, status = {}, 0, None
        for r in records:
            if not r:
                continue
            if r.startswith(b"status "):
                status = r
                continue
            size, when, path = r.split(b" ", 2)
            try:
                path = path.decode()
            except UnicodeDecodeError:  # Windows could not name it either
                self.odd += 1
                continue
            if path.startswith(self.root + "/"):
                path = path[len(self.root) + 1:]
                found[path] = File(path, int(size), int(when.split(b".")[0]))  # toybox cuts zeros off the fraction
        if status is None:
            raise self._failed()
        self.complete = status == b"status 0"
        return list(found.values())

    def checksum(self, files, cancel=None, tick=_noop) -> dict:
        """{path: Sum}, calculated on the phone. files: [(path, size, ...)]. Missing in the result: gone, unreadable, or changed
        while it was read. tick(bytes) after every batch."""
        out, batch, files = {}, [], list(files)
        for i, f in enumerate(files):
            batch.append(f)
            size = sum(x[1] for x in batch)
            if i + 1 < len(files) and len(batch) < BATCH_FILES and size < BATCH_BYTES:
                continue
            _check(cancel)
            r = self._shell(_SUMS, [f"{n}:{self._at(x[0])}" for n, x in enumerate(batch)], self.SILENT + size / 20e6, cancel)
            for line in r.decode("ascii", "replace").splitlines():
                m = re.fullmatch(r"(\d+) (\d+) (-?\d+) ([0-9a-f]{64})", line.strip())
                if m and int(m[1]) < len(batch):
                    out[batch[int(m[1])][0]] = Sum(int(m[2]), int(m[3]), m[4])
            tick(size)
            batch = []
        return out

    def pull(self, path, to, cancel=None, tick=_noop) -> None:
        """Copy one file to this PC. OSError if only this file is the problem. tick(bytes) as they arrive."""
        seen = 0

        def alive():
            nonlocal seen
            st = stat_of(to)
            n, seen = (st.st_size if st else 0) - seen, max(seen, st.st_size if st else 0)
            if n > 0:
                tick(n)
            return n > 0
        _, code = self._run("pull", self._at(path), to, limit=self.SILENT, cancel=cancel, alive=alive)
        if code:
            if self.state() != "ready":
                raise self._failed()
            if shutil.disk_usage(os.path.dirname(to)).free < 16 << 20:
                raise _Stop("There is not enough free space on this PC")
            raise OSError("it could not be copied from the phone")
        alive()

    def remove(self, path, size, mtime, sha256, trash=True, cancel=None) -> str:
        """Take one file off the phone, if at this moment it still has this size, time and content. trash: into Android's own,
        which empties itself after 30 days; otherwise for good. Returns "gone", "changed" or "failed" (it is still there)."""
        if not re.fullmatch(r"[0-9a-f]{64}", sha256 or ""):
            raise ValueError("No checksum")
        r = self._shell(_REMOVE, [f"0:{int(size)} {int(mtime)}:{sha256}:{int(bool(trash))}:{self._at(path)}"],
                        self.SILENT + size / 20e6, cancel)
        return {b"0 gone": "gone", b"0 changed": "changed"}.get(r.strip(), "failed")

    def lengths(self, cancel=None) -> dict:
        """{path: seconds} of the videos Android knows. Only good for suggestions; empty if it does not answer."""
        try:
            out = self._shell(_LENGTHS, cancel=cancel).decode("utf-8", "replace")
        except PhoneError:
            return {}
        start = self.root + "/"
        return {m[1][len(start):]: int(m[2]) / 1000 for m in re.finditer(r"^Row: \d+ _data=(.*), duration=(\d+)\s*$", out, re.M)
                if m[1].startswith(start)}

    def space(self) -> int | None:
        """Free bytes on the phone."""
        m = re.search(rb"\s\d+\s+\d+\s+(\d+)\s+\d+%", self._shell(_SPACE, [self.root]))
        return int(m[1]) * 1024 if m else None


    def has_trash(self) -> bool:
        sdk = self._shell(_SDK).strip()
        return sdk.isdigit() and int(sdk) >= HAS_TRASH


# ---------- which phone ----------
def find_adb(settings) -> str | None:
    sdk = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Android", "Sdk", "platform-tools", "adb.exe")
    app = os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "platform-tools", "adb.exe")  # next to PhotoVault.exe
    return next((p for p in (settings.adb_path, shutil.which("adb"), sdk, app) if p and os.path.isfile(p)), None)


def status(settings) -> dict:
    """What the page shows: {"state": "ready" or one of STATES, "text", "phone": short id, "model",
    "phones": [{"phone", "model", "state"}]}. Changes nothing anywhere, good to ask every few seconds."""
    out = {"state": "no_adb", "phone": None, "model": "", "phones": []}
    adb = find_adb(settings)
    if adb:
        try:
            found = Phone.devices(adb)
        except PhoneError as e:
            out["state"], found = e.state, None
        if found is not None:
            out["phones"] = [{"phone": p.id, "model": p.model, "state": s} for p, s in found]
            use = [x for x in found if x[1] == "ready"] or found
            out["state"] = "no_phone" if not use else "several" if len(use) > 1 else use[0][1]
            if len(use) == 1:
                out.update(phone=use[0][0].id, model=use[0][0].model)
    return {**out, "text": STATES.get(out["state"], "")}


def connect(settings, phone_id=None) -> Phone:
    """The phone that is ready, or the one with this short id. Raises PhoneError."""
    adb = find_adb(settings)
    if not adb:
        raise PhoneError("no_adb")
    found = [(p, s) for p, s in Phone.devices(adb) if phone_id in (None, p.id)]
    use = [x for x in found if x[1] == "ready"] or found
    if len(use) != 1:
        raise PhoneError("several" if use else "no_phone")
    if use[0][1] != "ready":
        raise PhoneError(use[0][1])
    return use[0][0]


# ---------- external drives ----------
def _roots() -> list:
    """Local drives with a letter. Not those in the network, asking a sleeping one can take minutes."""
    return [d for d in os.listdrives() if ctypes.windll.kernel32.GetDriveTypeW(d) in (2, 3)]


def _volumes(conn=None) -> dict:
    """{volume: where it is now}, None for two different disks that can't be told apart (one is a clone of the other).
    With conn, known originals get the drive letter of today."""
    found = {}
    for root in _roots():
        if stat_of(root):
            found.setdefault(originals.volume_of(root), []).append(root)
    out = {}
    for volume, roots in found.items():
        disks = {originals.disk_of(r) for r in roots}
        out[volume] = roots[0] if len(roots) == 1 or (len(disks) == 1 and None not in disks) else None
        if conn is not None and out[volume]:
            letter = os.path.splitdrive(roots[0])[0]
            conn.execute("UPDATE originals SET path=?1||rel WHERE volume=?2 AND path<>?1||rel", (letter, volume))
    if conn is not None:
        conn.commit()
    return out


def _existing(path) -> str:
    path = os.path.abspath(path)
    while not os.path.exists(path) and os.path.dirname(path) != path:
        path = os.path.dirname(path)
    return path


def _home_disks(settings) -> set:
    """The disks of this PC and its library. With None among them nothing counts as external."""
    return {originals.disk_of(_existing(p)) for p in
            (settings.organized_root, config.APP_DIR, os.environ.get("SystemDrive", "C:") + os.sep)}


def _external(path, home) -> str | None:
    """The physical disk of this file, if it is certainly not one of this PC but one that can be unplugged."""
    d = originals.disk_of(path)
    return d if d is not None and None not in home and d not in home and originals.plugged_in(path) else None


def _own(settings) -> list:
    return [*settings.library_roots, settings.organized_root, settings.quarantine_dir]


def _folders(settings, volumes) -> list:
    """The chosen folders on the drives that are connected, where the backup puts its files too (core/drives.py)."""
    return [os.path.join(root, t["folder"]) for t in settings.phone_targets if (root := volumes.get(t["volume"]))]


def target_problem(settings, folder, others=()) -> str:
    """Why originals can't be kept in this folder, or an empty string. others: chosen folders on the same drive."""
    store = os.path.join(folder, STORE)
    if originals.inside(store, _own(settings)):
        return "This folder belongs to the library. Originals need a folder of their own"
    mirrors, archives = backup.places(settings, others)
    mirrors += [*archives, *(os.path.join(os.path.dirname(a), backup.DB_DIR) for a in archives)]
    if any(originals.inside(store, [m]) or originals.inside(m, [store]) for m in mirrors):
        return "The backup puts its own files there. Choose the folder above it or another one"
    if not _external(_existing(folder), _home_disks(settings)):
        return "This folder is not certain to be on an external disk"
    return ""


def _label(root) -> str:
    name = ctypes.create_unicode_buffer(261)
    return name.value if ctypes.windll.kernel32.GetVolumeInformationW(root, name, 261, None, None, None, None, 0) else ""


def _others(settings, target, root) -> list:
    return [os.path.join(root, t["folder"]) for t in settings.phone_targets
            if t["volume"] == target["volume"] and os.path.normcase(t["folder"]) != os.path.normcase(target["folder"])]


def add_target(settings, folder) -> dict:
    """Also keep originals in this folder on an external drive. Raises ValueError with a text for the user. The caller saves."""
    folder = os.path.realpath(folder)
    if not os.path.isdir(folder):
        raise ValueError("That folder is not there")
    volume = originals.volume_of(folder)
    root = _volumes().get(volume)
    if not root or not originals.inside(folder, [root]):
        raise ValueError("This drive can't be recognised for certain")
    rel = os.path.relpath(folder, root)
    new = {"volume": volume, "folder": "" if rel == "." else rel, "name": _label(root)}
    problem = target_problem(settings, folder, _others(settings, new, root))
    if problem:
        raise ValueError(problem)
    for t in settings.phone_targets:
        if t["volume"] == volume and os.path.normcase(t["folder"]) == os.path.normcase(new["folder"]):
            return t
    settings.phone_targets.append(new)
    return new


def targets(settings, volumes=None) -> list:
    """The chosen folders: [{"volume", "folder", "name", "state", "problem", "path", "root", "disk", "free"}]. state: ready, away
    (not connected), twice (two connected drives look the same), refused (see "problem"). path to free only if ready."""
    volumes = _volumes() if volumes is None else volumes
    out = []
    for t in settings.phone_targets:
        t = {"volume": t["volume"], "folder": t["folder"], "name": t.get("name", ""), "state": "away", "problem": "", "path": None,
             "root": None, "disk": None, "free": None}
        out.append(t)
        root = volumes.get(t["volume"])
        if t["volume"] in volumes and not root:
            t.update(state="twice", problem="Two connected drives can't be told apart. Unplug one of them")
        elif root:
            path = os.path.join(root, t["folder"])
            problem = target_problem(settings, path, _others(settings, t, root))
            if problem:
                t.update(state="refused", problem=problem)
            else:
                t.update(state="ready", path=path, root=root, disk=originals.disk_of(root), free=shutil.disk_usage(root).free)
    return out


# ---------- files on this side ----------
_FORBIDDEN = re.compile(r'[<>:"|?*\\\x00-\x1f]')
_DEVICE = re.compile(r"(con|prn|aux|nul|com\d|lpt\d) *(\..*)?", re.I)


def _local(path) -> str:
    """A path from the phone as Windows can store it. Can't lead out of the folder it is put into."""
    out = []
    for part in path.split("/"):
        part = re.sub(r"[. ]+$", lambda m: "_" * len(m[0]), _FORBIDDEN.sub("_", part))
        out.append("_" + part if not part or _DEVICE.fullmatch(part) else part)
    return os.path.join(*out)


def _read(path, cancel=None, tick=_noop) -> tuple:
    """(SHA-256, the hash used in the index) of what is really on the disk, past the cache."""
    a, b = hashlib.sha256(), hashing.xxhash.xxh3_128()
    with originals.open_uncached(path) as f, mmap.mmap(-1, hashing.CHUNK) as buf:
        left = os.fstat(f.fileno()).st_size
        while left:
            _check(cancel)
            n = f.readinto(buf)
            if not n:
                raise OSError("it could not be read to the end")
            data = buf[:n]
            a.update(data)
            b.update(data)
            left -= n
            tick(n)
    return a.hexdigest(), b.hexdigest()


def _flush(path) -> None:
    with open(path, "r+b") as f:
        os.fsync(f.fileno())


def _place(src, store, rel, row, cancel, tick) -> str:
    """Put a verified copy of src at store\\rel, or under a free name beside it. If it is there already, that is the one."""
    base, ext = os.path.splitext(os.path.join(store, rel))
    for n in itertools.count():
        dst = f"{base}_{n}{ext}" if n else base + ext
        if not os.path.lexists(dst):
            break
        if os.path.isfile(dst) and os.path.getsize(dst) == row["size"] and _read(dst, cancel)[0] == row["sha256"]:
            return dst
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = os.path.join(store, TEMP)
    try:
        with open(src, "rb") as fi, open(tmp, "wb") as fo:
            while data := fi.read(hashing.CHUNK):
                _check(cancel)
                fo.write(data)
                tick(len(data))
        os.utime(tmp, (row["mtime"], row["mtime"]))
        _flush(tmp)
        if _read(tmp, cancel)[0] != row["sha256"]:
            raise _Skip("what was written is not the same as the original")
        _patient(os.rename, tmp, dst)  # refuses if there is a file by now
    finally:
        with contextlib.suppress(OSError):  # the drive may be gone; the next copy uses the same name
            os.remove(tmp)
    return dst


class _Meter:
    """Counts the bytes that are really moved."""

    def __init__(self, progress, total):
        self.progress, self.total, self.done, self.text, self.last = progress, total, 0, "", 0.0

    def add(self, n):
        self.done += n
        if time.monotonic() - self.last > 0.2:
            self.show()

    def show(self, text=None, done=None):
        self.text = text or self.text
        self.done = self.done if done is None else done
        self.last = time.monotonic()
        total = max(1, self.total >> 20)
        self.progress(min(self.done >> 20, total), total, self.text)


# ---------- what is here already ----------
def _in_library(conn, size, h) -> str | None:
    """The library file with this content, in full or as its lighter copy."""
    rows = conn.execute(f"""SELECT path, size, mtime FROM files WHERE size=?1 AND hash=?2 UNION ALL
                            SELECT files.path, files.size, files.mtime FROM files
                            JOIN lightened l ON l.key={marks.KEY} AND l.size=files.size
                            WHERE l.orig_size=?1 AND l.orig_hash=?2""", (size, h)).fetchall()
    for r in rows:
        st = stat_of(r["path"])
        if st and st.st_size == r["size"] and abs(st.st_mtime - r["mtime"]) < 1:
            return r["path"]
    return None


def _where(conn, settings, volumes, size, h) -> str | None:
    """A path in the library or on a drive that has this content. A lighter copy only counts if a drive has the original. A drive that is not connected is believed, one that is
    connected must have the file."""
    path = _in_library(conn, size, h)
    if path and os.path.getsize(path) == size:
        return path
    original = _original(conn, settings, volumes, size, h)
    return path or original if original else None


def _original(conn, settings, volumes, size, h) -> str | None:
    """Where a drive has this content, see _where()."""
    for r in conn.execute("SELECT volume, path FROM originals WHERE size=? AND hash=?", (size, h)).fetchall():
        if r["volume"] not in volumes:
            return r["path"]
        st = stat_of(r["path"])
        if st and st.st_size == size and not originals.inside(r["path"], _own(settings)):
            return r["path"]
    return None


def _only_light(conn, settings, volumes, size, sha) -> bool:
    """Does this PC have a lighter copy of this content, while no drive is known to have the original?"""
    return any(_in_library(conn, size, r["hash"]) and not _where(conn, settings, volumes, size, r["hash"]) for r in
               conn.execute("SELECT hash FROM checksums WHERE sha256=? AND size=?", (sha, size)).fetchall())


def _learn(conn, path, size, cancel, tick=_noop) -> tuple:
    sha, h = _read(path, cancel, tick)
    conn.execute("INSERT OR REPLACE INTO checksums(hash, size, sha256) VALUES (?,?,?)", (h, size, sha))
    conn.execute("UPDATE files SET hash=? WHERE path=? AND size=? AND hash IS NULL", (h, path, size))
    return sha, h


def _is_known(conn, settings, volumes, row, sha) -> bool:
    """Is this content of the phone here already? Then its row says so."""
    for r in conn.execute("SELECT hash FROM checksums WHERE sha256=? AND size=?", (sha, row["size"])).fetchall():
        place = _where(conn, settings, volumes, row["size"], r["hash"])
        if place:
            conn.execute("UPDATE phone_files SET state='known', sha256=?, hash=?, library=? WHERE id=?",
                         (sha, r["hash"], place, row["id"]))
            conn.commit()
            return True
    return False


def _compare(conn, settings, phone, volumes, rows, progress, cancel) -> set:
    """Find new files whose content is here already, without copying them: only files of the same size are read, on the phone and
    here, and each one once. Returns the ids where only a copy could tell, because the drive with the original is away."""
    sizes, here = {r["size"] for r in rows}, {}
    light = {r[0] for r in conn.execute("SELECT key FROM lightened")}
    for r in conn.execute(f"SELECT path, size, hash, {marks.KEY} AS key FROM files WHERE size>0").fetchall():
        if r["size"] in sizes and r["key"] not in light:
            here.setdefault(r["size"], []).append((r["hash"], r["path"]))
    for r in conn.execute("SELECT volume, path, size, hash FROM originals").fetchall():
        if r["size"] in sizes:
            here.setdefault(r["size"], []).append((r["hash"], r["path"] if r["volume"] in volumes else None))
    for r in conn.execute("SELECT DISTINCT orig_size, orig_hash FROM lightened").fetchall():
        if r["orig_size"] in sizes:
            here.setdefault(r["orig_size"], []).append((r["orig_hash"], None))
    rows = [r for r in rows if r["size"] in here]
    meter = _Meter(progress, 2 * sum(r["size"] for r in rows))
    meter.show("Comparing with the library")
    ask = [r for r in rows if not r["sha256"]]
    sums = {}
    for i in range(0, len(ask), BATCH_FILES):  # what is known is kept, also when stopped
        got = phone.checksum([(r["path"], r["size"]) for r in ask[i:i + BATCH_FILES]], cancel, meter.add)
        for r in ask[i:i + BATCH_FILES]:
            s = got.get(r["path"])
            if s and s[:2] == (r["size"], r["mtime"]):
                sums[r["id"]] = s.sha256
                conn.execute("UPDATE phone_files SET sha256=? WHERE id=?", (s.sha256, r["id"]))
        conn.commit()
    unsure = set()
    for r in rows:
        sha = r["sha256"] or sums.get(r["id"])
        if not sha or _is_known(conn, settings, volumes, r, sha):
            meter.add(r["size"])
            continue
        read, open_ = {x[0] for x in conn.execute("SELECT hash FROM checksums WHERE size=?", (r["size"],))}, set()
        same_size = here[r["size"]]
        same_size.sort(key=lambda x: x[1] is None)  # what can be read first
        for i, (h, path) in enumerate(same_size):
            if h in read:
                continue
            try:
                if not path or os.path.getsize(path) != r["size"]:
                    raise FileNotFoundError
                got = _learn(conn, path, r["size"], cancel)
            except InterruptedError:  # is an OSError too, here and below
                raise
            except OSError:
                open_.add(h)
                continue
            conn.commit()
            same_size[i] = (got[1], path)
            read.add(got[1])
            if got[0] == sha and _is_known(conn, settings, volumes, r, sha):
                break
        else:
            if open_ - read - {None}:
                unsure.add(r["id"])
        meter.add(r["size"])
    return unsure


# ---------- what is new ----------
def _refresh(conn, settings, phone, cancel) -> tuple:
    """Write down what is on the phone now. Returns (time of this look, how many other files there are)."""
    now, other, todo = time.time(), 0, []
    for f in phone.files(settings.phone_folders, cancel):
        if f.size and config.kind_of(os.path.splitext(f.path)[1]) in ("image", "video"):
            todo.append((phone.id, phone.model, *f, now, now))
        else:
            other += 1
    conn.executemany("""INSERT INTO phone_files(phone, model, path, size, mtime, first_seen, last_seen) VALUES (?,?,?,?,?,?,?)
                        ON CONFLICT(phone, path, size, mtime) DO UPDATE SET last_seen=excluded.last_seen, cleared=NULL""", todo)
    conn.commit()
    return now, other


def _fetch_lost(conn, settings, phone, volumes, now, ready) -> int:
    """Files that count as done or known, but a connected drive has lost the original (a power cut, damage, somebody deleted it) and
    the library has only the lighter copy, another content or nothing. As long as they are on the phone, they are copied again.
    Returns how many of them can't be, because no drive is ready: this PC has a lighter copy, and only the phone the original."""
    only_light = 0
    for r in conn.execute("SELECT * FROM phone_files WHERE phone=? AND last_seen=? AND state IN ('done', 'known')",
                          (phone.id, now)).fetchall():
        there = conn.execute("SELECT volume, path FROM originals WHERE size=? AND hash=?", (r["size"], r["hash"])).fetchall()
        if any(x["volume"] not in volumes or (st := stat_of(x["path"])) and st.st_size == r["size"] for x in there):
            continue
        path, state = _in_library(conn, r["size"], r["hash"]), None
        if path and os.path.getsize(path) != r["size"]:
            state = "copying" if ready else None  # brings the original to the drive, the lighter copy stays
            only_light += not ready
        elif not path and r["library"] and (os.path.exists(r["library"]) and not _is_it(r["library"], r) if
                                            originals.inside(r["library"], _own(settings)) else r["state"] == "known"):
            state = "new"  # a file that is gone from the library is different, the user has removed it
        if state:
            conn.execute("UPDATE phone_files SET state=? WHERE id=?", (state, r["id"]))
    conn.commit()
    return only_light


def _suggest(row, seconds, stills) -> str | None:
    """A kind from junk.KINDS, judged by name, folder and length only."""
    folder, _, name = row["path"].rpartition("/")
    kind = config.kind_of(os.path.splitext(name)[1])
    named = junk._by_name({"root": "", "rel": row["path"].replace("/", os.sep), "name": name, "kind": kind, "camera": None,
                           "path": row["path"]}, {})
    if named:
        return "forwarded" if named == "chat video" else named
    if kind == "video" and 0 < seconds <= junk.SHORT and os.path.splitext(row["path"])[0].lower() not in stills:
        return "short_videos"
    return None


def waiting(conn) -> dict:
    """Imported files whose original is on no drive yet, see catch_up()."""
    r = conn.execute("""SELECT COUNT(*), COALESCE(SUM(size), 0) FROM phone_files p WHERE state='done' AND NOT EXISTS
                        (SELECT 1 FROM originals o WHERE o.size=p.size AND o.hash=p.hash)""").fetchone()
    return {"files": r[0], "bytes": r[1]}


def look(conn, settings, phone, progress=_noop, cancel=None) -> dict:
    """What is new on the phone. Copies nothing. Scan the library first: a photo that was moved by hand counts as new otherwise.
        items     [{"id", "path", "name", "folder", "kind", "size", "mtime", "seconds", "suggest"}], newest first. suggest: a kind
                  from junk.KINDS or None
        files, bytes   of these
        unsure    of these, how many could turn out to be known once copied, because the drive with the originals is away
        only_light     files the phone has the only original of, while this PC has a lighter copy. Copied once a drive is ready
        known, left    files on the phone that are here already / that the user did not want
        other     neither photo nor video; `complete` is False if a folder could not be read, `odd` counts unusable names
        targets   see targets(), and "fits": room for everything new
        pc        {"free", "fits"}: room on this PC, in full if no drive is ready
        waiting   see waiting()"""
    lighten._ready(conn)
    progress(0, 0, "Looking at the phone")
    volumes = _volumes(conn)
    now, other = _refresh(conn, settings, phone, cancel)
    goals = targets(settings, volumes)
    ready = [g for g in goals if g["state"] == "ready"]
    only_light = _fetch_lost(conn, settings, phone, volumes, now, ready)
    sql = "SELECT * FROM phone_files WHERE phone=? AND last_seen=? AND state IN ('new', 'copying') ORDER BY mtime DESC, id DESC"
    fresh = [r for r in conn.execute(sql, (phone.id, now)).fetchall() if r["state"] == "new"]
    unsure = _compare(conn, settings, phone, volumes, fresh, progress, cancel)
    rows = conn.execute(sql, (phone.id, now)).fetchall()
    if not ready:  # nowhere to put their originals now
        light = {r["id"] for r in rows if r["sha256"] and _only_light(conn, settings, volumes, r["size"], r["sha256"])}
        rows = [r for r in rows if r["id"] not in light]
        unsure -= light
        only_light += len(light)
    lengths = phone.lengths(cancel) if any(config.kind_of(os.path.splitext(r["path"])[1]) == "video" for r in rows) else {}
    there = [os.path.splitext(r[0]) for r in conn.execute("SELECT path FROM phone_files WHERE phone=? AND last_seen=?", (phone.id, now))]
    stills = {stem.lower() for stem, ext in there if config.kind_of(ext) == "image"}
    items = []
    for r in rows:
        folder, _, name = r["path"].rpartition("/")
        items.append({"id": r["id"], "path": r["path"], "name": name, "folder": folder, "size": r["size"], "mtime": r["mtime"],
                      "kind": config.kind_of(os.path.splitext(name)[1]), "seconds": lengths.get(r["path"]),
                      "suggest": _suggest(r, lengths.get(r["path"], 0), stills)})
    total = sum(r["size"] for r in rows)
    for g in goals:
        g["fits"] = g["free"] >= total + RESERVE if g["state"] == "ready" else None
    count = dict(conn.execute("SELECT state, COUNT(*) FROM phone_files WHERE phone=? AND last_seen=? GROUP BY state",
                              (phone.id, now)).fetchall())
    return {"phone": phone.id, "model": phone.model, "items": items, "files": len(items), "bytes": total,
            "unsure": len(unsure), "only_light": only_light, "known": count.get("known", 0) + count.get("done", 0), "left": count.get("left", 0),
            "other": other, "complete": phone.complete, "odd": phone.odd, "targets": goals, "waiting": waiting(conn),
            "pc": {"free": shutil.disk_usage(_existing(settings.inbox)).free, "fits": not _pc_short(settings, rows, ready)}}


def leave_out(conn, ids, leave=True) -> int:
    """The user does not want these from the phone: no longer listed as new. leave=False takes that back."""
    a, b = ("left", "'new', 'copying'") if leave else ("new", "'left'")
    n = sum(conn.execute(f"UPDATE phone_files SET state=? WHERE id=? AND state IN ({b})", (a, int(i))).rowcount for i in ids)
    conn.commit()
    return n


# ---------- the import ----------
def _stage(settings, clean=False) -> str:
    """Staging folder on this PC, inside the one of the lighter copies that everything else leaves alone."""
    folder = os.path.join(settings.quarantine_dir, lighten.STAGE, "phone")
    if not clean:
        os.makedirs(folder, exist_ok=True)
    elif os.path.isdir(folder):
        for n in os.listdir(folder):
            if re.fullmatch(r"\d+_\d+(\.light)?\.\w+", n):
                with contextlib.suppress(OSError):
                    _patient(os.remove, os.path.join(folder, n))
        for d in (folder, os.path.dirname(folder)):
            with contextlib.suppress(OSError):
                os.rmdir(d)
    return folder


def _gb(n) -> str:
    return f"{n / 1024**3:.1f} GB"


def _pc_short(settings, rows, goals) -> str:
    """Why these files don't fit on this PC, or nothing. With a drive only one file at a time is here in full."""
    if not rows:
        return ""
    stage, inbox = _existing(os.path.join(settings.quarantine_dir, lighten.STAGE)), _existing(settings.inbox)
    big, total = max(r["size"] for r in rows), sum(r["size"] for r in rows)
    apart = originals.volume_of(stage) != originals.volume_of(inbox)
    for folder, need in ((stage, 2 * big if goals else big), (inbox, (big if apart else 2 * big) if goals else total)):
        free = shutil.disk_usage(folder).free
        if free < need + RESERVE:
            return f"There is not enough free space on this PC: {_gb(need + RESERVE)} needed, {_gb(free)} free"
    return ""


def _to_drive(conn, settings, goal, row, src, cancel, tick, skip=()) -> str | None:
    """Path of the verified original on this drive. None if it could not be put there; goal["problem"] says why. skip: folders where
    a copy that is there already does not count."""
    if goal["problem"] == GONE:
        return None
    try:
        if originals.volume_of(goal["root"]) != goal["volume"]:
            raise FileNotFoundError(goal["root"])
        for r in conn.execute("SELECT path FROM originals WHERE volume=? AND size=? AND hash=?",
                              (goal["volume"], row["size"], row["hash"])).fetchall():
            st = stat_of(r["path"])
            if st and st.st_size == row["size"] and not originals.inside(r["path"], [*_own(settings), *skip]) and \
                    _read(r["path"], cancel)[0] == row["sha256"]:  # the lighter copy will rely on it
                return r["path"]
        if shutil.disk_usage(goal["root"]).free < row["size"] + RESERVE:
            goal["problem"] = FULL
            return None
        path = _place(src, os.path.join(goal["path"], STORE), os.path.join(_local(row["model"]), _local(row["path"])), row, cancel, tick)
        st = os.stat(path)
        conn.execute("INSERT OR REPLACE INTO originals(volume, rel, path, size, mtime, hash) VALUES (?,?,?,?,?,?)",
                     (goal["volume"], os.path.splitdrive(path)[1], path, st.st_size, st.st_mtime, row["hash"]))
        conn.commit()
        goal["files"] += 1
        goal["bytes"] += row["size"]
        return path
    except InterruptedError:
        raise
    except (_Skip, OSError) as e:
        there = stat_of(goal["root"])
        goal["problem"] = GONE if not there or originals.volume_of(goal["root"]) != goal["volume"] else FULL if _full(e) else str(e)
        return None


def _goals(settings, volumes) -> list:
    return [{**g, "files": 0, "bytes": 0} for g in targets(settings, volumes) if g["state"] == "ready"]


def _is_it(path, row) -> bool:
    """Is this library file the imported photo, in full or as its untouched lighter copy?"""
    try:
        m = originals.read_marker(path)
        return bool(m and m.intact and (m.hash, m.size) == (row["hash"], row["size"])) or \
            os.path.getsize(path) == row["size"] and hashing.full_hash(path) == row["hash"]
    except OSError:
        return False


def _own_time(conn, row, tmp) -> None:
    """Marks belong to a size and a time, and a phone only knows full seconds. If another photo has both already (a burst in a
    format with a fixed size), this one gets a later time, otherwise it would be hidden or captioned like the other."""
    def taken(key):
        for r in conn.execute(f"SELECT path, hash FROM files WHERE size=? AND {marks.KEY}=?", (row["size"], key)).fetchall():
            try:
                if (r["hash"] or hashing.full_hash(r["path"])) != row["hash"]:
                    return True
            except OSError:
                return True
        return conn.execute("SELECT 1 FROM lightened WHERE was=? AND orig_hash<>?", (key, row["hash"])).fetchone()
    for later in range(0, 120, 2):  # every disk can store two seconds
        os.utime(tmp, (row["mtime"] + later, row["mtime"] + later))
        if not taken(key_of(os.stat(tmp))):
            return
    raise _Skip("other files have the same size and time")


def _to_library(conn, settings, row, tmp, drive, cancel) -> tuple:
    """Put the photo into the Inbox: the lighter copy if `drive` has the original. Returns (its size there, why it is in full)."""
    why, dst = "no drive has the original", row["library"]
    if not dst or not _is_it(dst, row):
        dst = _in_library(conn, row["size"], row["hash"])
    if dst and not drive and os.path.getsize(dst) != row["size"]:
        raise _Skip(NO_DRIVE)  # so it must not count as done
    if dst:
        why = "it was here in full already"
    else:  # otherwise the last run was cut off right after this step
        _own_time(conn, row, tmp)
        src, dst = tmp, journal.unique_dest(os.path.join(settings.inbox, _local(row["model"]), _local(row["path"])))
        if drive:
            base, ext = os.path.splitext(tmp)
            light = f"{base}.light{ext}"
            why = lighter.shrink(tmp, light, cancel, still_only=True)
            if not why and dates.mp4_created(light) != dates.mp4_created(tmp):
                why = "it would lose its date"
            if not why and originals.read_marker(light)[:2] != (row["hash"], row["size"]):
                why = "check failed"
            if not why:
                st = os.stat(tmp)
                try:
                    lighten._own_key(conn, light, st, key_of(st), hashing.full_hash(light, cancel), dst)
                    _flush(light)
                    src = light
                except _Skip as e:
                    why = str(e)
        _check(cancel)
        conn.execute("UPDATE phone_files SET library=? WHERE id=?", (dst, row["id"]))
        conn.commit()
        _patient(journal.safe_move, src, dst)
    scanner.index_paths([dst], settings, conn)  # recognises the lighter copy by its marker
    st = os.stat(dst)
    if st.st_size == row["size"]:
        conn.execute("UPDATE files SET hash=? WHERE path=?", (row["hash"], dst))
    else:
        why = ""
        conn.execute("UPDATE lightened SET drive=? WHERE key=? AND orig_hash=? AND drive=''", (drive or "", key_of(st), row["hash"]))
        lighten.remember_place(conn, key_of(st), tmp)
    return st.st_size, why


def _fetch(phone, row, now, tmp, cancel, meter) -> tuple:
    """Copy one file from the phone until it is certainly the same. Returns (SHA-256, the hash used in the index)."""
    sha = now.sha256
    for _ in range(2):
        with contextlib.suppress(FileNotFoundError):
            os.remove(tmp)
        phone.pull(row["path"], tmp, cancel, meter.add)
        os.utime(tmp, (row["mtime"], row["mtime"]))
        _flush(tmp)
        got = _read(tmp, cancel)
        again = got[0] != sha and phone.checksum([(row["path"], row["size"])], cancel).get(row["path"])
        if not again and got[0] != sha or again and again[:2] != (row["size"], row["mtime"]):
            raise _Skip("it is just being changed on the phone")
        if again:
            sha = again.sha256
        if got[0] == sha:
            return got
    raise _Skip("it arrived damaged twice")


def _import(conn, settings, phone, volumes, row, now, goals, stage, cancel, meter, out) -> None:
    n, size = row["id"], row["size"]
    going_on = row["state"] == "copying" and row["sha256"] == now.sha256
    if not going_on and _is_known(conn, settings, volumes, row, now.sha256):
        out["known"] += 1
        return
    light = not goals and going_on and _in_library(conn, size, row["hash"])
    if light and os.path.getsize(light) != size and _is_known(conn, settings, volumes, row, now.sha256):
        out["known"] += 1  # cut off just before the end, and the drive with the original is away now
        return
    if not goals and _only_light(conn, settings, volumes, size, now.sha256):
        raise _Skip(NO_DRIVE)
    problem = _pc_short(settings, [row], goals)
    if problem:
        raise _Stop(problem)
    tmp = os.path.join(stage, f"{n}_{os.getpid()}{os.path.splitext(_local(row['path']))[1]}")
    sha, h = _fetch(phone, row, now, tmp, cancel, meter)
    conn.execute("INSERT OR REPLACE INTO checksums(hash, size, sha256) VALUES (?,?,?)", (h, size, sha))
    if not going_on and _is_known(conn, settings, volumes, row, sha):  # only the copy could tell
        out["known"] += 1
        return
    conn.execute("UPDATE phone_files SET state='copying', sha256=?, hash=?, model=? WHERE id=?", (sha, h, phone.model, n))
    conn.commit()
    row = conn.execute("SELECT * FROM phone_files WHERE id=?", (n,)).fetchone()
    drives = [p for g in goals if (p := _to_drive(conn, settings, g, row, tmp, cancel, meter.add))]
    after, why = _to_library(conn, settings, row, tmp, drives[0] if drives else None, cancel)
    conn.execute("UPDATE phone_files SET state='done' WHERE id=?", (n,))
    conn.commit()
    out["copied"] += 1
    out["bytes"] += size
    out["after"] += after
    out["only_here"] += not drives
    if why:
        out["full"][why] = out["full"].get(why, 0) + 1
    else:
        out["lighter"] += 1


def run(conn, settings, phone, ids=None, partly=False, progress=_noop, cancel=None) -> dict:
    """Import from the phone: `ids` from look(), or everything new. Scan the library before, see look(). Afterwards catch_up(), if a drive is connected.
    partly: also start when not everything fits. Can be stopped at any time, the next run goes on from there. Returns
        status    "ok", "cancelled" or "stopped: ..."
        copied, bytes      files that came over, and their size on the phone
        lighter, after     how many are lighter copies in the library, and what all of them take up there
        full      {reason: files} that are in the library in full
        known     were here already
        only_here have their original on no drive yet
        skipped   [(path on the phone, reason)], tried again next time
        drives    [{"name", "path", "files", "bytes", "problem"}]; problem: "disconnected", "full" or a text
        later     result of catch_up() or None
        op        number in the history or None
        lost      which of STATES ended it, or None
        missed    numbers in phone_files of the skipped ones, in the same order"""
    lighten._ready(conn)
    out = {"status": "ok", "copied": 0, "bytes": 0, "lighter": 0, "after": 0, "full": {}, "known": 0, "only_here": 0, "skipped": [],
           "drives": [], "later": None, "op": None, "lost": None, "missed": []}
    goals = []
    try:
        if ids is None:
            ids = [i["id"] for i in look(conn, settings, phone, progress, cancel)["items"]]
        volumes = _volumes(conn)
        goals = _goals(settings, volumes)
        rows = [r for i in ids if (r := conn.execute("SELECT * FROM phone_files WHERE id=? AND phone=? AND state IN "
                                                     "('new', 'copying', 'left')", (int(i), phone.id)).fetchone())]
        rows.sort(key=lambda r: (r["mtime"], r["id"]))
        total = sum(r["size"] for r in rows)
        if not partly:
            short = _pc_short(settings, rows, goals) or next(
                (f"There is not enough free space on the drive {g['name'] or g['path']}: {_gb(total + RESERVE)} needed, "
                 f"{_gb(g['free'])} free" for g in goals if rows and g["free"] < total + RESERVE), "")
            if short:
                raise _Stop(short)
        _stage(settings, clean=True)  # left by a crash
        stage = _stage(settings)
        if rows:
            phone.files([], cancel)  # a phone that was restarted and is still locked would seem to be empty
        meter, step, sums = _Meter(progress, total * (1 + len(goals))), 0, {}
        for i, row in enumerate(rows, 1):
            _check(cancel)
            meter.show(f"Copying from the phone {i:,}/{len(rows):,}", step)
            if row["id"] not in sums:
                batch, size = [], 0
                for r in rows[i - 1:i - 1 + BATCH_FILES]:
                    if batch and size + r["size"] > BATCH_BYTES:
                        break
                    batch.append(r)
                    size += r["size"]
                got = phone.checksum([(r["path"], r["size"]) for r in batch], cancel)
                if len(got) < len({r["path"] for r in batch}):
                    phone.files([], cancel)  # missing, or restarted in between and locked?
                sums.update({r["id"]: got.get(r["path"]) for r in batch})
            now = sums[row["id"]]
            try:
                if not now or now[:2] != (row["size"], row["mtime"]):
                    raise _Skip("it is not on the phone any more, or was changed")
                _import(conn, settings, phone, volumes, row, now, goals, stage, cancel, meter, out)
            except InterruptedError:
                raise
            except (_Skip, OSError) as e:
                conn.rollback()
                if _full(e):
                    raise _Stop("The disk of this PC is full") from None
                out["skipped"].append((row["path"], str(e)))
                out["missed"].append(row["id"])
            finally:
                conn.commit()
                for n in os.listdir(stage):
                    if n.startswith(f"{row['id']}_"):
                        with contextlib.suppress(OSError):
                            os.remove(os.path.join(stage, n))
            step += row["size"] * (1 + len(goals))
        meter.show(done=step)
        if goals:
            out["later"] = catch_up(conn, settings, progress, cancel)
    except InterruptedError:
        out["status"] = "cancelled"
    except (_Stop, PhoneError) as e:
        out["status"], out["lost"] = f"stopped: {e}", getattr(e, "state", None)
    finally:
        _stage(settings, clean=True)
        out["drives"] = [{k: g[k] for k in ("name", "path", "files", "bytes", "problem")} for g in goals]
        if out["copied"]:
            out["op"] = db.new_op(conn, "import", f"Import from {phone.model}: {out['copied']:,} new, {out['lighter']:,} of them as "
                                                  f"lighter copies, {out['only_here']:,} with their original only on this PC", False)
        conn.commit()
    return out


def _again(settings, phone_id, wait, progress, cancel) -> Phone | None:
    """The same phone as soon as it is ready again, None if it does not come back in time."""
    end = time.monotonic() + wait
    while True:
        _check(cancel)
        try:
            phone = connect(settings, phone_id)
            phone.files([], cancel)  # raises while it is locked
            return phone
        except PhoneError as e:
            if e.state in ("no_adb", "several") or time.monotonic() > end:
                return None
            progress(0, 0, "The phone was disconnected. Plug it in again, then this goes on by itself" if e.state == "no_phone" else
                     f"{e}. Then this goes on by itself")
        for _ in range(10):
            _check(cancel)
            time.sleep(0.2)


def run_on(conn, settings, phone, ids=None, partly=False, progress=_noop, cancel=None, wait=WAIT) -> dict:
    """run(), but when the phone drops off it waits for the same phone and goes on where it was. Every round checks everything
    like the first. Gives up when the phone stays away for `wait` seconds, or drops off five times without one more file."""
    all_, idle = None, 0
    while True:
        try:
            r = run(conn, settings, phone, ids, partly, progress, cancel)
        except OSError as e:
            if all_ is None:
                raise
            all_.update(status=f"stopped: {e}", lost=None)  # what came over before still counts
            break
        if all_ is None:
            all_, drives, skipped = r, {d["path"]: d for d in r["drives"]}, dict(zip(r["missed"], r["skipped"]))
        else:
            for k in ("copied", "bytes", "lighter", "after", "known", "only_here"):
                all_[k] += r[k]
            for why, n in r["full"].items():
                all_["full"][why] = all_["full"].get(why, 0) + n
            for d in r["drives"]:
                was = drives.get(d["path"], {"files": 0, "bytes": 0})
                drives[d["path"]] = {**d, "files": was["files"] + d["files"], "bytes": was["bytes"] + d["bytes"]}
            for path in drives.keys() - {d["path"] for d in r["drives"]}:
                drives[path] = {**drives[path], "problem": GONE}  # was there before the phone dropped off
            skipped.update(zip(r["missed"], r["skipped"]))
            all_.update(status=r["status"], lost=r["lost"], later=r["later"] or all_["later"], op=r["op"] or all_["op"])
        idle = 0 if r["copied"] or r["known"] else idle + 1
        if not r["lost"] or idle >= 5:
            break
        try:
            back = _again(settings, phone.id, wait, progress, cancel)
        except InterruptedError:
            all_.update(status="cancelled", lost=None)
            break
        if back is None:
            break
        phone = back
    here = {r["id"] for r in conn.execute("SELECT id FROM phone_files WHERE phone=? AND state IN ('done', 'known')", (phone.id,))}
    skipped = {i: x for i, x in skipped.items() if i not in here}  # a later round may have got it. By number: an older version has the same path
    all_.update(drives=list(drives.values()), missed=list(skipped), skipped=list(skipped.values()))
    return all_


def _wanted(conn, settings, progress=_noop, cancel=None) -> list:
    """What every chosen drive should have in full, each content once: imported files, files that were here already in another way,
    and everything of which the library only has a lighter copy. Without what is in the sorted library in full: that gets to the
    drives as it is (core/backup.py). Imported files go there at once, so that lighter copies can be made. It goes by the index, so
    that should know where the files are now."""
    out, text = {}, "Working out which originals the drives should have"
    progress(0, 0, text)
    imported = conn.execute("""SELECT MIN(state) AS state, model, path, size, mtime, hash, sha256 FROM phone_files
                             WHERE state IN ('done', 'known') AND hash IS NOT NULL GROUP BY size, hash ORDER BY mtime, id""").fetchall()
    light = conn.execute(f"""SELECT l.orig_size AS size, l.orig_mtime AS mtime, l.orig_hash AS hash, files.path AS path,
                             (SELECT sha256 FROM checksums c WHERE c.hash=l.orig_hash AND c.size=l.orig_size) AS sha256
                             FROM lightened l JOIN files ON files.size=l.size AND {marks.KEY}=l.key
                             GROUP BY l.orig_size, l.orig_hash ORDER BY l.orig_mtime, l.id""").fetchall()

    def each(rows, before=0):
        for i, r in enumerate(rows, before + 1):
            if i % 200 == 0:
                _check(cancel)
                progress(i, len(imported) + len(light), f"{text} {i:,}/{len(imported) + len(light):,}")
            yield r
    for r in each(imported):
        if r["state"] == "done" or not _sorted_in_full(conn, settings, r["size"], r["hash"]):
            out[r["size"], r["hash"]] = {**dict(r), "name": r["path"].rpartition("/")[2]}
    for r in each(light, len(imported)):
        if (r["size"], r["hash"]) not in out and _in_library(conn, r["size"], r["hash"]) and \
                not _sorted_in_full(conn, settings, r["size"], r["hash"]):
            root = settings.organized_root
            rel = os.path.relpath(r["path"], root) if originals.inside(r["path"], [root]) else os.path.basename(r["path"])
            out[r["size"], r["hash"]] = {**dict(r), "model": FROM_PC, "path": rel.replace(os.sep, "/"), "name": os.path.basename(rel)}
    return list(out.values())


def _sorted_in_full(conn, settings, size, h) -> bool:
    return any((st := stat_of(r[0])) and st.st_size == size and originals.inside(r[0], [settings.organized_root])
               for r in conn.execute("SELECT path FROM files WHERE size=? AND hash=?", (size, h)).fetchall())


def _sources(conn, row) -> list:
    """Files that could have the original in full, the library first. Each is checked before it counts."""
    out = [r["path"] for r in conn.execute("SELECT path FROM files WHERE size=? AND (hash=? OR hash IS NULL) ORDER BY hash IS NULL",
                                           (row["size"], row["hash"]))]
    out += [r["path"] for r in conn.execute("SELECT path FROM originals WHERE size=? AND hash=?", (row["size"], row["hash"]))]
    return [p for p in out if (st := stat_of(p)) and st.st_size == row["size"]]


def _clean(goal) -> None:
    """Take away the one unfinished copy a drive can have when it was unplugged. The next copy would only write over it."""
    tmp = os.path.join(goal["path"], STORE, TEMP)
    with contextlib.suppress(OSError):
        if stat.S_ISREG(os.lstat(tmp).st_mode) and originals.volume_of(goal["root"]) == goal["volume"]:
            os.remove(tmp)


def _bring(conn, settings, goal, row, sources, skip, cancel, tick) -> str:
    """Put this original on this drive. An empty string if it is there now, otherwise why not."""
    why, stop = "", goal["problem"]
    for src in sources:
        if stop == GONE:
            return GONE
        goal["problem"] = ""
        try:
            if not row["sha256"]:  # until now only the hash of the index is known
                sha, h = _learn(conn, src, row["size"], cancel)
                if h != row["hash"]:
                    raise _Skip("the other copy is not the same any more")
                row["sha256"] = sha
            if _to_drive(conn, settings, goal, row, src, cancel, tick, skip):
                goal["problem"] = stop
                return ""
            why = goal["problem"]
            stop = why if why in (GONE, FULL) else stop
        except InterruptedError:
            raise
        except (_Skip, OSError) as e:
            why = str(e)
    goal["problem"] = stop
    return why


def catch_up(conn, settings, progress=_noop, cancel=None) -> dict:
    """Bring originals to every connected drive that does not have them, see _wanted(): from the library, if it has the file in
    full, or from any connected drive. They go into the folder STORE of that drive. The library is not changed; core/lighten.py can
    make its files lighter afterwards.
    Returns {"status", "files", "bytes", "drives": as in run(), each with its "volume", "folder" and "missing": [(name, why)] of what
    is not there in full now, "nowhere": files of which no full copy can be reached now, "needed": those of them the library still
    has as a lighter copy}. What is neither in the library nor known on one of the chosen drives is not missed by anybody."""
    lighten._ready(conn)
    volumes = _volumes(conn)
    goals = [{**g, "missing": []} for g in _goals(settings, volumes)]
    out = {"status": "ok", "files": 0, "bytes": 0, "drives": [], "nowhere": 0, "needed": 0}
    todo, chosen = [], {t["volume"] for t in settings.phone_targets}
    mirrors, archives = backup.places(settings, _folders(settings, volumes))
    in_mirror, in_archive = originals.within(mirrors), originals.within(archives)

    def counts(path, row) -> bool:
        """Not what the backup will put into its archive, or has there already."""
        st = stat_of(path)
        return bool(st) and st.st_size == row["size"] and not in_archive(path) and \
            (not in_mirror(path) or bool(_in_library(conn, row["size"], row["hash"])))
    try:
        for g in goals:
            _clean(g)
        wanted = _wanted(conn, settings, progress, cancel) if goals else []
        for n, g in enumerate(goals):
            for i, row in enumerate(wanted, n * len(wanted)):
                _check(cancel)
                if i % 200 == 0:
                    progress(i, len(wanted) * len(goals), f"Looking for originals on the drives {i:,}/{len(wanted) * len(goals):,}")
                have = conn.execute("SELECT path FROM originals WHERE volume=? AND size=? AND hash=?",
                                    (g["volume"], row["size"], row["hash"])).fetchall()
                if not any(counts(r[0], row) for r in have):
                    todo.append((g, row))
        meter, lost, needed = _Meter(progress, sum(r["size"] for _, r in todo)), set(), set()
        for i, (g, row) in enumerate(todo, 1):
            _check(cancel)
            meter.show(f"Bringing originals to the drives {i:,}/{len(todo):,}")
            light, sources = _in_library(conn, row["size"], row["hash"]), _sources(conn, row)
            if sources:
                why = _bring(conn, settings, g, row, sources, archives if light else [*archives, *mirrors], cancel, meter.add)
                if not why:
                    out["files"] += 1
                    out["bytes"] += row["size"]
            else:
                lost.add((row["size"], row["hash"]))
                if light:
                    needed.add((row["size"], row["hash"]))
                away = {r[0] for r in conn.execute("SELECT volume FROM originals WHERE size=? AND hash=?",
                                                   (row["size"], row["hash"]))} - set(volumes)
                why = "the drive that has it is not connected" if away and light or away & chosen else \
                    "it was not found on any connected drive" if light else ""
            if why:
                g["missing"].append((row["name"], why))
        out["nowhere"], out["needed"] = len(lost), len(needed)
    except InterruptedError:
        out["status"] = "cancelled"
    finally:
        out["drives"] = [{**{k: g[k] for k in ("name", "path", "files", "bytes", "volume", "folder", "missing")},
                          "problem": g["problem"] or next((why for _, why in g["missing"]), "")} for g in goals]
        if out["files"]:
            db.new_op(conn, "import", f"{out['files']:,} originals brought to external drives", False)
        conn.commit()
    return out


# ---------- free space on the phone ----------
def _on_disks(conn, settings, row, volumes, home, disk=_external) -> tuple:
    """({physical disk: [paths that should have the original]}, how many drives that are not connected should have it)"""
    found = {}
    in_mirror, in_archive = map(originals.within, backup.places(settings, _folders(settings, volumes)))
    for p in originals.candidates(conn, settings, row["size"], row["hash"]):
        # The archive gets emptied, and what the library does not have any more goes there with the next backup
        if in_archive(p) or in_mirror(p) and not _in_library(conn, row["size"], row["hash"]):
            continue
        st = stat_of(p)
        d = disk(p, home) if st and st.st_size == row["size"] else None
        if d:
            found.setdefault(d, []).append(p)
    away = {r[0] for r in conn.execute("SELECT volume FROM originals WHERE size=? AND hash=?", (row["size"], row["hash"]))} - set(volumes)
    return found, len(away)


def clearable(conn, settings, phone, progress=_noop, cancel=None) -> dict:
    """What could be removed from the phone, because an external disk that is connected has the original. Not proven yet, that is
    what clear() does. It only takes files from the last list made here.
        items     [{"id", "path", "name", "kind", "size", "mtime", "disks", "away"}], oldest first. disks: on how many connected
                  external disks the original is; away: on how many drives more that are not connected (they don't count)
        files, bytes   of these
        two       of these, how many are on two disks or more
        kept      {reason: files} on the phone that can't be cleared
        complete, odd   as in look(). Nothing here speaks for files outside settings.phone_folders"""
    progress(0, 0, "Looking at the phone")
    volumes, home = _volumes(conn), _home_disks(settings)
    conn.execute("UPDATE phone_files SET offered=NULL WHERE phone=?", (phone.id,))
    now, _ = _refresh(conn, settings, phone, cancel)
    rows = conn.execute("SELECT * FROM phone_files WHERE phone=? AND last_seen=? ORDER BY mtime, id", (phone.id, now)).fetchall()
    items, kept, disks = [], collections.Counter(), {}

    def disk(path, home):
        folder = os.path.dirname(path)
        if folder not in disks:
            disks[folder] = _external(folder, home)
        return disks[folder]
    for i, r in enumerate(rows, 1):
        _check(cancel)
        if i % 200 == 0:
            progress(i, len(rows), f"Looking for originals {i:,}/{len(rows):,}")
        if r["state"] not in ("done", "known") or not r["sha256"] or not r["hash"]:
            kept["not wanted" if r["state"] == "left" else "not copied yet"] += 1
            continue
        found, away = _on_disks(conn, settings, r, volumes, home, disk)
        if not found:
            kept["the drive with the original is not connected" if away else "no original on an external drive is known"] += 1
            continue
        items.append({"id": r["id"], "path": r["path"], "name": r["path"].rpartition("/")[2], "size": r["size"], "mtime": r["mtime"],
                      "kind": config.kind_of(os.path.splitext(r["path"])[1]), "disks": len(found), "away": away})
    conn.executemany("UPDATE phone_files SET offered=? WHERE id=?", [(now, x["id"]) for x in items])
    conn.commit()
    return {"phone": phone.id, "items": items, "files": len(items), "bytes": sum(x["size"] for x in items),
            "two": sum(x["disks"] > 1 for x in items), "kept": dict(kept),
            "complete": phone.complete, "odd": phone.odd}


def clear(conn, settings, phone, chosen, disks=1, trash=True, progress=_noop, cancel=None) -> dict:
    """Remove these files from the phone: ids from the last clearable(), confirmed by the user. For each one, originals on `disks`
    different external disks are read in full, then the phone compares its own file and removes it in the same command.
    trash: into Android's trash, where it can be brought back for 30 days, but takes up space until then. Otherwise for good.
    Returns {"status", "cleared", "bytes", "kept": [(path, reason)], "items": [{"id", "disks": how many were read}], "op"}."""
    need = max(1, int(disks))
    out = {"status": "ok", "cleared": 0, "bytes": 0, "kept": [], "items": [], "op": None}
    rows = []
    for i in dict.fromkeys(int(i) for i in chosen):
        r = conn.execute("SELECT * FROM phone_files WHERE id=?", (i,)).fetchone()
        if not r or r["phone"] != phone.id or not r["offered"] or r["cleared"] or r["state"] not in ("done", "known"):
            raise ValueError("Something chosen is not on the last list. Look again")  # before anything is removed
        rows.append(r)
    if rows and trash and not phone.has_trash():
        raise ValueError("This phone has no trash, that needs Android 11 or newer. Nothing was removed")
    volumes, home = _volumes(conn), _home_disks(settings)
    meter = _Meter(progress, sum(r["size"] for r in rows) * need)
    try:
        for i, r in enumerate(rows, 1):
            _check(cancel)
            meter.show(f"Checking originals and clearing the phone {i:,}/{len(rows):,}", sum(x["size"] for x in rows[:i - 1]) * need)
            good, damaged = {}, False
            for disk, paths in _on_disks(conn, settings, r, volumes, home)[0].items():
                for p in paths if len(good) < need else ():
                    try:
                        if _read(p, cancel, meter.add)[0] == r["sha256"]:
                            good[disk] = p
                            break
                        damaged = True
                        conn.execute("DELETE FROM originals WHERE path=?", (p,))  # the next look at the drive reads it again
                        conn.commit()
                    except InterruptedError:
                        raise
                    except OSError:
                        pass
            if len(good) < need or any(_external(p, home) != d for d, p in good.items()):
                out["kept"].append((r["path"], "the original on the drive is not the same any more" if damaged else
                                    f"no original could be read on {need} external disks" if need > 1 else
                                    "the original on the drive could not be read"))
                continue
            what = phone.remove(r["path"], r["size"], r["mtime"], r["sha256"], trash)  # no Stop here, the phone goes on anyway
            if what == "changed":  # it has to be looked at again, there may be a new photo under this name
                conn.execute("UPDATE phone_files SET state='new', sha256=NULL, offered=NULL WHERE id=?", (r["id"],))
            if what != "gone":
                out["kept"].append((r["path"], "it was changed on the phone" if what == "changed" else "the phone did not allow it"))
                continue
            conn.execute("UPDATE phone_files SET cleared=?, offered=NULL WHERE id=?", (time.time(), r["id"]))
            conn.commit()
            out["cleared"] += 1
            out["bytes"] += r["size"]
            out["items"].append({"id": r["id"], "disks": len(good)})
    except InterruptedError:
        out["status"] = "cancelled"
    except PhoneError as e:
        out["status"] = f"stopped: {e}"
    finally:
        if out["cleared"]:
            out["op"] = db.new_op(conn, "phone", f"{out['cleared']:,} files ({_gb(out['bytes'])}) "
                                  f"{'moved to the trash of' if trash else 'deleted from'} {phone.model}. Their originals were read "
                                  "on the external drive just before", False)
        conn.commit()
    return out
