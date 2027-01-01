"""Smaller copies of photos and videos, for the phone import and for core/lighten.py.

The rule: a lighter version is only used if it passes every check. In any doubt the original is copied instead.
The source file is only ever read. Every lighter file says which original it was made from (core/originals.py)."""
import contextlib
import ctypes
import errno
import functools
import json
import os
import shutil
import struct
import subprocess
import threading
from xml.etree import ElementTree

from PIL import Image, IptcImagePlugin

from . import hashing, originals

PHOTO_QUALITY = 82
AV1_QP = 100            # AV1 quantizer (0-255) and HEVC quantizer (0-51), measured on phone clips
HEVC_QP = 29
WORTH_IT = 0.85         # keep the original unless the lighter file is at most this share of its size
VIDEO_EXT = {".mp4", ".mov", ".m4v"}
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_BEHIND = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)  # whatever the user does on this PC goes first


class _Keep(Exception):
    """Not a failure: this file is better kept as it is. The text says why."""


# One encode keeps the graphics chip busy, more at once only share it. The second one fills the gaps while a file is opened and
# closed. Everything else about a video is work for the processor and can go on for more files meanwhile.
_CHIP = threading.BoundedSemaphore(2)


@contextlib.contextmanager
def _chip(cancel):
    while not _CHIP.acquire(timeout=.2):
        if cancel is not None and cancel.is_set():
            raise InterruptedError
    try:
        yield
    finally:
        _CHIP.release()


@functools.cache
def _family():
    """A Windows job object: every ffmpeg in it ends together with this process, also if this one crashes or is killed.
    None if there is no such thing here."""
    if os.name != "nt" or ctypes.sizeof(ctypes.c_void_p) != 8:
        return None
    k = ctypes.WinDLL("kernel32")
    k.CreateJobObjectW.restype = ctypes.c_void_p
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    k.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    k.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    job = k.CreateJobObjectW(None, None)
    limits = ctypes.create_string_buffer(144)  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    struct.pack_into("<I", limits, 16, 0x2000)  # LimitFlags: KILL_ON_JOB_CLOSE
    return (k, job) if job and k.SetInformationJobObject(job, 9, limits, 144) else None


def _run(args, cancel=None):
    """Run ffmpeg/ffprobe and return (exit code, stdout, stderr); stops at once when cancelled."""
    p = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, encoding="utf-8", errors="replace", creationflags=_NO_WINDOW | _BEHIND)
    try:
        if family := _family():
            family[0].AssignProcessToJobObject(family[1], int(p._handle))
        while True:
            with contextlib.suppress(subprocess.TimeoutExpired):
                out, err = p.communicate(timeout=0.3)
                return p.returncode, out, err
            if cancel is not None and cancel.is_set():
                raise InterruptedError
    except BaseException:
        p.kill()
        p.communicate()
        raise


# XMP that only says how the file is stored (HDR layer, motion photo) or repeats the camera data. It can go.
_ADOBE, _GOOGLE = "http://ns.adobe.com/", "http://ns.google.com/photos/1.0/"
_TECHNICAL = ("adobe:ns:meta/", "http://www.w3.org/", _ADOBE + "hdr-gain-map/", _ADOBE + "xap/1.0/mm/", _ADOBE + "xap/1.0/sType/",
              _ADOBE + "xmp/note/", _GOOGLE + "camera/", _GOOGLE + "container/", "http://ns.apple.com/HDRGainMap/",
              "http://ns.apple.com/pixeldatainfo/")
_CAMERA = (_ADOBE + "tiff/1.0/", _ADOBE + "exif/1.0/", "http://cipa.jp/exif/1.0/")
_WORDS = {"ImageDescription", "UserComment", "Artist", "Copyright"}  # there, but written by people
_BASIC = {_ADOBE + "xap/1.0/": {"CreatorTool", "CreateDate", "ModifyDate", "MetadataDate"}, _ADOBE + "photoshop/1.0/": {"DateCreated"}}


def _has_notes(im) -> bool:
    """Does the photo have a rating, keywords, a description, 360 degree data or anything else that would get lost?"""
    if set(IptcImagePlugin.getiptcinfo(im) or ()) & {(2, 5), (2, 25), (2, 105), (2, 116), (2, 120)}:
        return True
    parts, mark = {}, b"http://ns.adobe.com/xmp/extension/\0"  # a long description goes on in further blocks
    for name, data in getattr(im, "applist", ()):
        if name == "APP1" and data.startswith(mark):
            guid, at = data[len(mark):len(mark) + 32], len(mark) + 32
            parts.setdefault(guid, []).append((struct.unpack_from(">I", data, at + 4)[0], data[at + 8:]))
    for xmp in [im.info.get("xmp"), *(b"".join(x for _, x in sorted(p)) for p in parts.values())]:
        if not xmp:
            continue
        try:
            tree = ElementTree.fromstring(xmp.strip(b"\0 \r\n\t"))
        except (ElementTree.ParseError, ValueError):
            return True
        if (tree.text or "").strip():  # not the usual form
            return True
        for el in tree.iter():
            for full, value in [(el.tag, el.text), *el.attrib.items()]:
                space, _, name = full[1:].partition("}") if full.startswith("{") else ("", "", full)
                if space.startswith(_TECHNICAL) or not space or (space.startswith(_CAMERA) and name not in _WORDS) or \
                        name in _BASIC.get(space, ()) or (name == "Rating" and str(value).strip() == "0"):
                    continue
                return True
    return False


def _photo(src, tmp, still_only=False):
    with open(src, "rb") as f:
        data = f.read()
    if not still_only and (b"MotionPhoto" in data or b"MicroVideo" in data):
        raise _Keep("motion photo")
    with Image.open(src) as im:
        if im.format not in ("JPEG", "MPO"):
            raise _Keep("not a JPEG")
        im.load()
        size, exif, icc = im.size, im.info.get("exif", b""), im.info.get("icc_profile")
        if im.mode not in ("RGB", "L"):
            raise _Keep("unusual colours")
        if _has_notes(im):
            raise _Keep("has a rating, keywords or other notes")
        text = originals.marker_text(hashing.xxhash.xxh3_128_hexdigest(data), len(data)).encode()
        # Without the XMP block: it describes the HDR layer, which the lighter file no longer has.
        im.save(tmp, "JPEG", quality=PHOTO_QUALITY, optimize=True, progressive=True, exif=exif, icc_profile=icc, xmp=b"",
                extra=b"\xff\xfe" + struct.pack(">H", len(text) + 2) + text)  # a comment of its own, before the old one
    originals.seal(tmp)
    with Image.open(tmp) as new:
        new.load()
        if new.size != size or new.info.get("exif", b"") != exif:
            raise _Keep("check failed")


def _probe(path, cancel=None):
    code, out, _ = _run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path], cancel)
    if code:
        raise _Keep("can't be read")
    d = json.loads(out)
    video = [s for s in d["streams"] if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")]
    if len(video) != 1:
        raise _Keep("no single video track")
    if len(d["streams"]) > 1 + sum(s["codec_type"] == "audio" for s in d["streams"]):
        raise _Keep("has extra tracks")
    v = video[0]
    turned = any(abs(int(x.get("rotation", 0))) in (90, 270) for x in v.get("side_data_list", []))
    w, h = v["width"], v["height"]
    return {"codec": v["codec_name"], "size": (h, w) if turned else (w, h), "transfer": v.get("color_transfer", ""),
            "deep": "10" in v.get("pix_fmt", "") or "12" in v.get("pix_fmt", ""),
            "seconds": float(d["format"]["duration"]), "frames": int(v.get("nb_frames") or 0), "audio": sum(s["codec_type"] == "audio" for s in d["streams"]),
            "created": (d["format"].get("tags") or {}).get("creation_time"), "comment": (d["format"].get("tags") or {}).get("comment")}


def _video(src, tmp, cancel):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise _Keep("ffmpeg is not installed")
    a = _probe(src, cancel)
    if a["deep"] or a["transfer"] in ("arib-std-b67", "smpte2084"):
        raise _Keep("HDR video")
    if a["codec"] == "av1":
        raise _Keep("already small")
    # AMD's AV1 encoder only stores sizes in steps of 64x16 and pads the rest (1080p gets extra lines). HEVC is exact.
    # ffmpeg turns portrait clips upright first, so the size as shown is what counts.
    if a["size"][0] % 64 == 0 and a["size"][1] % 16 == 0:
        codec, qp = ["-c:v", "av1_amf"], str(AV1_QP)
    else:
        codec, qp = ["-c:v", "hevc_amf", "-tag:v", "hvc1"], str(HEVC_QP)
    text = originals.marker_text(hashing.full_hash(src, cancel), os.path.getsize(src))
    if a["comment"]:
        text = f"{a['comment']}\n{text}"
    with _chip(cancel):
        code, _, err = _run(["ffmpeg", "-v", "error", "-y", "-i", src, "-map", "0:v:0", "-map", "0:a?", "-map_metadata", "0",
                             "-metadata", f"comment={text}",
                             "-fps_mode", "passthrough", *codec, "-quality", "quality", "-rc", "cqp",
                             "-qp_i", qp, "-qp_p", qp, "-c:a", "copy", "-movflags", "+faststart",
                             "-f", "mp4", tmp], cancel)
    if code:
        if "No space left" in err:
            raise OSError(errno.ENOSPC, "The disk is full")
        raise _Keep("the graphics chip could not encode it")
    originals.seal(tmp)
    b = _probe(tmp, cancel)
    if b["size"] != a["size"] or b["audio"] != a["audio"] or b["created"] != a["created"] \
            or abs(b["seconds"] - a["seconds"]) > 0.5 or not a["frames"] or abs(b["frames"] - a["frames"]) > 1:
        raise _Keep("check failed")
    code, _, err = _run(["ffmpeg", "-v", "error", "-xerror", "-i", tmp, "-fps_mode", "passthrough",
                         "-enc_time_base", "demux", "-f", "null", "-"], cancel)  # plays to the end?
    if code or err.strip():
        raise _Keep("check failed")


def shrink(src: str, tmp: str, cancel=None, still_only=False) -> str:
    """Write a lighter version of src to tmp and return "". Otherwise the reason why the original is better kept; what is
    in tmp then is worthless. still_only: of a motion photo keep just the picture, without its video."""
    ext = os.path.splitext(src)[1].lower()
    try:
        if ext in (".jpg", ".jpeg"):
            _photo(src, tmp, still_only)
        elif ext in VIDEO_EXT:
            _video(src, tmp, cancel)
        else:
            return "kind of file"
        if os.path.getsize(tmp) > os.path.getsize(src) * WORTH_IT:
            return "would save too little"
        m = originals.read_marker(tmp)
        return "" if m and m.intact else "check failed"
    except _Keep as e:
        return str(e)
    except InterruptedError:
        raise
    except Exception as e:  # damaged or odd file: an exact copy is always right
        if isinstance(e, OSError) and e.errno:  # the disk, not the file (Pillow's own errors have no number)
            raise
        return f"could not be made smaller ({e.__class__.__name__})"


def copy(src: str, dst: str, cancel=None, still_only=False) -> dict:
    """Write a lighter version of src to dst, or an exact verified copy. Never overwrites. still_only: see shrink().
    Returns {"lighter", "before", "after", "why"}; `why` says why an original was kept."""
    if os.path.exists(dst):
        raise FileExistsError(dst)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    before, st = os.path.getsize(src), os.stat(src)
    tmp = f"{dst}.{os.getpid()}.pvtmp"
    try:
        why = shrink(src, tmp, cancel, still_only)
        if why:
            h = hashing.copy_with_hash(src, tmp, cancel)
            if hashing.full_hash(tmp, cancel) != h:
                raise OSError(f"verification failed: {src}")
        os.utime(tmp, (st.st_atime, st.st_mtime))
        os.rename(tmp, dst)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return {"lighter": not why, "before": before, "after": os.path.getsize(dst), "why": why}
