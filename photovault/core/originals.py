"""Originals of lighter copies: recognising both, and proving that an original exists somewhere else.

Once a photo on this PC is only a lighter copy, its original may exist a single time. So nothing in the app may archive,
replace or call an original unnecessary unless a byte-identical one can be read at that moment on another physical disk.
Unknown always means no.

Every lighter file says in a comment which original it was made from (JPEG comment, `comment` tag in videos). So it is
recognised even if the index is lost."""
import collections
import contextlib
import ctypes
import mmap
import os
import re
import sqlite3
import struct
import time

from . import db, hashing, marks, places

MTIME_SLACK = 2.0  # FAT/exFAT store times with 2 s resolution
STORE = "Phone"  # folder for the originals from the phone, inside each folder of settings.phone_targets
KINDS = {".jpg", ".jpeg", ".mp4", ".mov", ".m4v"}  # what core/lighter.py can make smaller
NOTES = ("marks", "geo", "quality", "kept_series", "kept_suggestions", "rough_dates", "not_childhood", "not_on_wall")  # tables with a marks.KEY in the column `key`
_TEXT = "PhotoVault lighter copy. Original: xxh3-128 {}, {:015d} bytes. This file: {:015d} bytes."
_MARKER = re.compile(rb"PhotoVault lighter copy\. Original: xxh3-128 ([0-9a-f]{32}), (\d{15}) bytes\. This file: (\d{15}) bytes\.")
Marker = collections.namedtuple("Marker", "hash size intact")  # of the original; intact: the file was not changed since


# ---------- files and disks ----------
def volume_of(path) -> str:
    """The volume a file is really on, also behind junctions, links and subst drives."""
    return str(os.stat(path).st_dev)


def disk_of(path) -> str | None:
    """The number of the physical disk a file is really on. None if it can't be told: network, virtual and spanned drives,
    disks that are not connected. Needs no admin rights."""
    return _disk(path)[0]


def plugged_in(path) -> bool:
    """Is this disk attached from outside: FireWire, USB, SD card or MMC? A second disk inside the PC is not."""
    return _disk(path)[1] in (4, 7, 12, 13)


def _disk(path) -> tuple:
    """(number of the physical disk, how it is attached: STORAGE_BUS_TYPE), or (None, None)."""
    if os.name != "nt" or not os.path.exists(path):
        return None, None
    from ctypes import wintypes as w
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = w.HANDLE
    k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE]
    k.DeviceIoControl.argtypes = [w.HANDLE, w.DWORD, w.LPVOID, w.DWORD, w.LPVOID, w.DWORD, w.LPDWORD, w.LPVOID]
    k.CloseHandle.argtypes = [w.HANDLE]
    root, volume = ctypes.create_unicode_buffer(1024), ctypes.create_unicode_buffer(64)
    if not k.GetVolumePathNameW(os.path.realpath(path), root, 1024) or k.GetDriveTypeW(root) not in (2, 3) or \
            not k.GetVolumeNameForVolumeMountPointW(root, volume, 64):
        return None, None
    h = k.CreateFileW(volume.value.rstrip("\\"), 0, 3, None, 3, 0, None)
    if h == w.HANDLE(-1).value:
        return None, None
    try:
        out, n = ctypes.create_string_buffer(1024), w.DWORD()
        # IOCTL_STORAGE_QUERY_PROPERTY: how the disk is attached. Unknown, iSCSI, virtual, file-backed and pooled don't count
        if not k.DeviceIoControl(h, 0x2D1400, struct.pack("<III", 0, 0, 0), 12, out, 1024, n, None) or \
                (bus := struct.unpack_from("<I", out.raw, 28)[0]) in (0, 9, 14, 15, 16):
            return None, None
        # IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS
        if not k.DeviceIoControl(h, 0x560000, None, 0, out, 1024, n, None) or struct.unpack_from("<I", out.raw)[0] != 1:
            return None, None
        return str(struct.unpack_from("<I", out.raw, 8)[0]), bus
    finally:
        k.CloseHandle(h)


def apart(a, b) -> bool:
    """Are these two files certainly on different physical disks?"""
    x, y = disk_of(a), disk_of(b)
    return x is not None and y is not None and x != y


def key_of(st) -> str:
    """marks.KEY of a file on disk."""
    return f"{st.st_size}|{int(st.st_mtime * 100 + 0.00005)}"


def stat_of(path):
    try:
        return os.stat(path)
    except OSError:
        return None


def open_uncached(path):
    """Open for reading past Windows' memory cache, so that what is compared really comes from the drive."""
    if os.name == "nt":
        import msvcrt
        create = ctypes.WinDLL("kernel32", use_last_error=True).CreateFileW
        create.argtypes = [ctypes.c_wchar_p, *[ctypes.c_uint32] * 2, ctypes.c_void_p, *[ctypes.c_uint32] * 2, ctypes.c_void_p]
        create.restype = ctypes.c_void_p
        # read, shared; existing file; no buffering + sequential
        h = create(path, 0x80000000, 3, None, 3, 0x20000000 | 0x08000000, None)
        if h not in (None, ctypes.c_void_p(-1).value):
            return open(msvcrt.open_osfhandle(h, os.O_RDONLY), "rb", buffering=0)
    return open(path, "rb", buffering=0)


def same(path, drive, cancel=None) -> bool:
    """Byte for byte. The buffer comes from mmap because uncached reading needs an aligned one."""
    with open(path, "rb") as a, open_uncached(drive) as b, mmap.mmap(-1, hashing.CHUNK) as buf:
        left = os.fstat(a.fileno()).st_size
        if os.fstat(b.fileno()).st_size != left:
            return False
        while left:
            if cancel is not None and cancel.is_set():
                raise InterruptedError
            n = b.readinto(buf)
            if not n or a.read(n) != buf[:n]:
                return False
            left -= n
    return True


def within(folders):
    """inside() for many paths: the folders are only looked up once."""
    tops = tuple(os.path.normcase(os.path.realpath(f)).rstrip("\\/") + os.sep for f in folders if f)
    return lambda path: bool(tops) and (os.path.normcase(os.path.realpath(path)) + os.sep).startswith(tops)


def inside(path, folders) -> bool:
    return within(folders)(path)


# ---------- the marker in a lighter file ----------
def marker_text(hash_, size) -> str:
    return _TEXT.format(hash_, size, 0)


def seal(path) -> None:
    """Write the file's own size into its marker. Any later change of the file is noticed by that."""
    with open(path, "r+b") as f:
        with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
            found = _MARKER.search(m)
            at = found.start(3) if found else None
        if at is None:
            raise ValueError("no marker")
        f.seek(at)
        f.write(b"%015d" % os.path.getsize(path))


def _comments(f, size) -> bytes:
    """Where the marker can be. Reads only the beginning of a JPEG and the description of a video."""
    head, out = f.read(12), b""
    if head[:2] == b"\xff\xd8":
        pos = 2
        while pos + 4 <= size:
            f.seek(pos)
            ff, kind, n = struct.unpack(">BBH", f.read(4))
            if ff != 0xFF or kind in (0xD9, 0xDA) or n < 2:  # end, or damaged
                break
            if kind == 0xFE:
                out += f.read(n - 2) + b"\n"
            pos += 2 + n
    elif head[4:8] == b"ftyp":
        for kind, a, b in places._boxes(f, 0, size):
            if kind == b"moov":
                return b"".join([places._part(f, c, d) for kind2, c, d in places._boxes(f, a, b) if kind2 == b"udta"])
    return out


def read_marker(path) -> Marker | None:
    """Which original a lighter file was made from. None for every other file. OSError if it can't be read."""
    if os.path.splitext(path)[1].lower() not in KINDS | {".pvtmp"}:
        return None
    with open(path, "rb") as f:
        size = os.fstat(f.fileno()).st_size
        try:
            m = _MARKER.search(_comments(f, size))
        except (struct.error, ValueError, OverflowError):  # damaged
            return None
    return Marker(m[1].decode(), int(m[2]), int(m[3]) == size) if m else None


# ---------- notes about a file ----------
def note_tables(conn) -> list:
    return [t for t in NOTES if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone()]


def copy_notes(conn, was, key, replace=True) -> None:
    """Everything known under the key `was` also counts for `key`. Without replace, what `key` has already stays."""
    for t in note_tables(conn):
        if replace:
            conn.execute(f"DELETE FROM {t} WHERE key=?", (key,))
        rest = "".join(", " + r["name"] for r in conn.execute(f"PRAGMA table_info({t})") if r["name"] != "key")
        conn.execute(f"INSERT OR IGNORE INTO {t}(key{rest}) SELECT ?{rest} FROM {t} WHERE key=?", (key, was))


# ---------- the index ----------
def recognise(conn, items) -> int:
    """Take lighter files into the index that it does not know: it was lost, or they were made on import. items: (path, size,
    modified time). Marks of the original count for them at once. Does not commit."""
    n = 0
    for path, size, mtime in items:
        if os.path.splitext(path)[1].lower() not in KINDS:
            continue
        key = f"{size}|{int(mtime * 100 + 0.00005)}"
        if conn.execute("SELECT 1 FROM lightened WHERE key=?", (key,)).fetchone():
            continue
        try:
            m = read_marker(path)
            if not m or not m.intact:
                continue
            h = hashing.full_hash(path)
        except OSError:
            continue
        known = {r[0] for r in conn.execute("SELECT hash FROM lightened WHERE orig_hash=?", (m.hash,))}
        if known and h not in known:  # changed without getting another size
            continue
        was = f"{m.size}|{key.split('|')[1]}"
        conn.execute("""INSERT INTO lightened(op_id, path, key, was, size, mtime, hash, orig_size, orig_mtime, orig_hash, stage,
                                              qpath, drive, ts, state) VALUES (0,?,?,?,?,?,?,?,?,?,'','','',?,'emptied')""",
                     (path, key, was, size, mtime, h, m.size, mtime, m.hash, time.time()))
        copy_notes(conn, was, key, replace=False)
        n += 1
    return n


def merge(conn, other_db) -> int:
    """Take over what another copy of the index (the one on the backup disk) knows about lighter copies."""
    if not os.path.isfile(other_db):
        return 0
    n = 0
    with contextlib.suppress(sqlite3.Error):  # too old or damaged
        c = sqlite3.connect("file:" + os.path.abspath(other_db).replace("\\", "/").replace("%", "%25").replace("#", "%23")
                            .replace("?", "%3f") + "?mode=ro&immutable=1", uri=True)
        try:
            c.row_factory = sqlite3.Row
            rows = c.execute("SELECT * FROM lightened").fetchall()
        finally:
            c.close()
        mine = {tuple(r) for r in conn.execute("SELECT key, orig_hash FROM lightened")}
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(lightened)") if r["name"] != "id"]
        for r in rows:
            if (r["key"], r["orig_hash"]) not in mine:  # its operations are not in this index, so neither is their number
                conn.execute(f"INSERT INTO lightened({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                             [0 if x == "op_id" else "" if x == "stage" else r[x] for x in cols])
                n += 1
        conn.commit()
    return n


# ---------- proof ----------
def candidates(conn, settings, size, hash_) -> list:
    """Paths that had this content when they were last read. Not in folders the app itself moves files in."""
    paths = [r[0] for r in conn.execute("""SELECT drive FROM lightened WHERE orig_size=?1 AND orig_hash=?2 AND drive<>''
                                           UNION SELECT path FROM originals WHERE size=?1 AND hash=?2 ORDER BY 1""", (size, hash_))]
    own = [*settings.library_roots, settings.organized_root, settings.quarantine_dir]
    return [p for p in paths if not inside(p, own)]


def proof(conn, settings, path, size, hash_, cancel=None, outside=()) -> tuple:
    """(another file with exactly this content, "") - read just now, on another physical disk than `path` and not in one of
    the folders `outside`. Or (None, why not)."""
    why = "no original on another disk is known"
    for d in candidates(conn, settings, size, hash_):
        if inside(d, outside):
            continue
        if not os.path.exists(d):
            why = "the drive with the original is not connected"
        elif not apart(path, d):
            why = "the other copy is not certain to be on another disk"
        else:
            try:
                if same(path, d, cancel):
                    return d, ""
                why = "the copy on the drive is not the same any more"
            except InterruptedError:
                raise
            except OSError:
                why = "it could not be compared with the drive"
    return None, why


class Known:
    """What is known about lighter copies, for code that has to leave their originals alone. Learns from the markers in files.
    Without a connection it only knows those."""

    def __init__(self, conn, cancel=None, progress=lambda *a: None):
        self.conn, self.cancel, self.progress = conn, cancel, progress
        self.copies, self.hashes, self.drives, self.read = {}, {}, set(), {}
        for r in conn.execute("SELECT * FROM lightened") if conn else ():
            self.copies.setdefault(r["size"], []).append((r["mtime"], r["orig_hash"], r["hash"]))
            self.hashes.setdefault(r["orig_size"], set()).add(r["orig_hash"])
            if r["drive"]:
                self.drives.add(os.path.normcase(r["drive"]))

    def copy_of(self, path, st) -> str | None:
        """The hash of its original if this is a lighter copy that nobody has changed. st: (size, modified time)"""
        for mtime, orig, _ in self.copies.get(st[0], ()):
            if abs(mtime - st[1]) <= MTIME_SLACK:
                return orig
        try:
            m = read_marker(path)
            if not m:
                return None
            self.hashes.setdefault(m.size, set()).add(m.hash)
            if not m.intact:
                return None
            made = {x[2] for xs in self.copies.values() for x in xs if x[1] == m.hash}
            if made and hashing.full_hash(path, self.cancel) not in made:
                return None
        except InterruptedError:
            raise
        except OSError:
            return None
        if self.conn:
            recognise(self.conn, [(path, *st)])
            self.conn.commit()
        return m.hash

    def _hash(self, path, st) -> str:
        """The content of a file on a drive; read once and then remembered in the table `originals`."""
        k = (path, *st)
        if k not in self.read:
            where = (volume_of(path), os.path.splitdrive(os.path.abspath(path))[1])
            r = self.conn and self.conn.execute("SELECT hash FROM originals WHERE volume=? AND rel=? AND size=? AND mtime=?",
                                                (*where, *st)).fetchone()
            if r:
                self.read[k] = r["hash"]
            else:
                self.progress(0, 0, f"Checking originals... {len(self.read):,}")
                self.read[k] = hashing.full_hash(path, self.cancel)
                if self.conn:
                    self.conn.execute("INSERT OR REPLACE INTO originals(volume, rel, path, size, mtime, hash) VALUES (?,?,?,?,?,?)",
                                      (*where, os.path.abspath(path), *st, self.read[k]))
                    self.conn.commit()  # the next one can take minutes, and nobody else could write until then
        return self.read[k]

    def keep(self, path, st) -> str | None:
        """Something that is true (its hash) if this file on a backup disk is an original that must stay exactly where it
        is: one of a lighter copy, and the library does not have it in full."""
        listed = os.path.normcase(os.path.abspath(path)) in self.drives
        if not listed and st[0] not in self.hashes:
            return None
        try:
            h = self._hash(path, st)
        except InterruptedError:
            raise
        except OSError:
            return "unknown"
        if not listed and h not in self.hashes[st[0]]:
            return None
        return None if self._in_library(path, st[0], h) else h

    def _in_library(self, path, size, h) -> bool:
        for r in self.conn.execute(f"SELECT path FROM files WHERE size=? AND {marks.KEY} NOT IN (SELECT key FROM lightened)",
                                   (size,)).fetchall() if self.conn else ():
            st = stat_of(r["path"])
            if not st or st.st_size != size:
                continue
            k = (r["path"], st.st_size, st.st_mtime)
            try:
                if k not in self.read:
                    self.read[k] = hashing.full_hash(r["path"], self.cancel)
                if self.read[k] == h and apart(r["path"], path):
                    return True
            except InterruptedError:
                raise
            except OSError:
                pass
        return False
