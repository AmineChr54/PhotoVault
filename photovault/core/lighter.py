"""Smaller copies of photos and videos, for the phone import and for core/lighten.py.

The rule: a lighter version is only used if it passes every check. In any doubt the original is copied instead.
The source file is only ever read."""
import errno
import json
import os
import shutil
import subprocess

from PIL import Image

from . import hashing

PHOTO_QUALITY = 82
AV1_QP = 100            # AV1 quantizer (0-255) and HEVC quantizer (0-51), measured on phone clips
HEVC_QP = 29
WORTH_IT = 0.85         # keep the original unless the lighter file is at most this share of its size
VIDEO_EXT = {".mp4", ".mov", ".m4v"}
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class _Keep(Exception):
    """Not a failure: this file is better kept as it is. The text says why."""


def _run(args, cancel=None):
    """Run ffmpeg/ffprobe and return (exit code, stdout, stderr); stops at once when cancelled."""
    p = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, encoding="utf-8", errors="replace", creationflags=_NO_WINDOW)
    while True:
        try:
            out, err = p.communicate(timeout=0.3)
            return p.returncode, out, err
        except subprocess.TimeoutExpired:
            if cancel is not None and cancel.is_set():
                p.kill()
                p.communicate()
                raise InterruptedError from None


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
        # Without the XMP block: it describes the HDR layer, which the lighter file no longer has.
        im.save(tmp, "JPEG", quality=PHOTO_QUALITY, optimize=True, progressive=True, exif=exif, icc_profile=icc, xmp=b"")
    with Image.open(tmp) as new:
        new.load()
        if new.size != size or new.info.get("exif", b"") != exif:
            raise _Keep("check failed")


def _probe(path):
    code, out, _ = _run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path])
    if code:
        raise _Keep("can't be read")
    d = json.loads(out)
    video = [s for s in d["streams"] if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")]
    if len(video) != 1:
        raise _Keep("no single video track")
    v = video[0]
    turned = any(abs(int(x.get("rotation", 0))) in (90, 270) for x in v.get("side_data_list", []))
    w, h = v["width"], v["height"]
    return {"codec": v["codec_name"], "size": (h, w) if turned else (w, h), "transfer": v.get("color_transfer", ""),
            "deep": "10" in v.get("pix_fmt", "") or "12" in v.get("pix_fmt", ""),
            "seconds": float(d["format"]["duration"]), "audio": sum(s["codec_type"] == "audio" for s in d["streams"]),
            "created": (d["format"].get("tags") or {}).get("creation_time")}


def _video(src, tmp, cancel):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise _Keep("ffmpeg is not installed")
    a = _probe(src)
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
    code, _, err = _run(["ffmpeg", "-v", "error", "-y", "-i", src, "-map", "0:v:0", "-map", "0:a?", "-map_metadata", "0",
                         "-fps_mode", "passthrough", *codec, "-quality", "quality", "-rc", "cqp",
                         "-qp_i", qp, "-qp_p", qp, "-c:a", "copy", "-movflags", "+faststart",
                         "-f", "mp4", tmp], cancel)
    if code:
        if "No space left" in err:
            raise OSError(errno.ENOSPC, "The disk is full")
        raise _Keep("the graphics chip could not encode it")
    b = _probe(tmp)
    if b["size"] != a["size"] or b["audio"] != a["audio"] or b["created"] != a["created"] \
            or abs(b["seconds"] - a["seconds"]) > 0.5:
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
        return "would save too little" if os.path.getsize(tmp) > os.path.getsize(src) * WORTH_IT else ""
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
