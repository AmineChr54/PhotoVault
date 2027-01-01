"""Simple photo edits: rotate, straighten, crop, light, colour. The original is only read, the result is a new file.

An edit is a dict that fits into JSON; missing keys mean "unchanged":
    rotate      0, 90, 180 or 270, clockwise
    flip        True mirrors left and right
    straighten  -45..45 degrees, clockwise like CSS rotate()
    crop        [x, y, w, h], fractions of the rotated and straightened picture
    light, contrast, warmth, colour   -100..100

Order: EXIF orientation, rotate, flip, straighten, crop, warmth, light, contrast, colour. In CSS terms the first ones are
`transform: rotate(<straighten>deg) scaleX(-1) rotate(<rotate>deg)`.

The page previews edits itself, so its formulas have to stay the same as in inner_size(), curves() and matrix()."""
import errno
import io
import itertools
import math
import os
import re
import threading
import time

from PIL import Image, ImageCms, ImageOps, UnidentifiedImageError

from . import dates, db, marks, scanner  # dates also lifts Pillow's size limit

TONES = ("light", "contrast", "warmth", "colour")
NEUTRAL = {"rotate": 0, "flip": False, "straighten": 0.0, "crop": [0.0, 0.0, 1.0, 1.0], **dict.fromkeys(TONES, 0.0)}
JPEG_MAX = 65500  # pixels per side
_saving = threading.Lock()  # one copy at a time gets its key, name and index row
_T = Image.Transpose
_TURN = {90: _T.ROTATE_270, 180: _T.ROTATE_180, 270: _T.ROTATE_90}  # Pillow turns the other way round


# ---------- the edit ----------
def _number(v, low, high, message) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not low <= v <= high:  # NaN fails the comparison too
        raise ValueError(message)
    return float(v)


def check(edit) -> dict:
    """The edit with every key present and valid. Raises ValueError with a message for the user."""
    if not isinstance(edit, dict):
        raise ValueError("The edit can't be read")
    unknown = [str(k) for k in edit if k not in NEUTRAL]
    if unknown:
        raise ValueError("Unknown edit: " + ", ".join(sorted(unknown)))
    e = {**NEUTRAL, **edit}
    turn = _number(e["rotate"], 0, 270, "Rotate must be 0, 90, 180 or 270")
    if turn % 90:
        raise ValueError("Rotate must be 0, 90, 180 or 270")
    if not isinstance(e["flip"], bool):
        raise ValueError("Flip must be on or off")
    out = {"rotate": int(turn), "flip": e["flip"], "straighten":
           round(_number(e["straighten"], -45, 45, "Straighten must be between -45 and 45 degrees"), 2) + 0.0}
    crop = e["crop"] if e["crop"] is not None else NEUTRAL["crop"]
    if not isinstance(crop, (list, tuple)) or len(crop) != 4:
        raise ValueError("The crop needs four numbers: left, top, width and height")
    x, y, w, h = (_number(v, -1e-6, 1 + 1e-6, "The crop is outside the picture") for v in crop)
    if w <= 0 or h <= 0:
        raise ValueError("The crop is empty")
    if x + w > 1 + 1e-6 or y + h > 1 + 1e-6:  # the page's own rounding is fine
        raise ValueError("The crop is outside the picture")
    x, y = max(0.0, x), max(0.0, y)
    out["crop"] = [x, y, min(w, 1 - x), min(h, 1 - y)]
    if out["crop"][2] <= 0 or out["crop"][3] <= 0:
        raise ValueError("The crop is empty")
    for k in TONES:
        out[k] = round(_number(e[k], -100, 100, f"{k.capitalize()} must be between -100 and 100"), 2) + 0.0
    return out


# ---------- formulas shared with the page ----------
def inner_size(w: int, h: int, degrees: float) -> tuple:
    """Largest upright rectangle (centred, whole pixels) inside a w x h picture turned by this angle."""
    s, c = abs(math.sin(math.radians(degrees))), abs(math.cos(math.radians(degrees)))
    if min(w, h) <= 2 * s * c * max(w, h) or abs(s - c) < 1e-9:  # two corners touch the long sides
        half = min(w, h) / 2
        iw, ih = (half / s, half / c) if w >= h else (half / c, half / s)
    else:  # all four corners touch
        d = c * c - s * s
        iw, ih = (w * c - h * s) / d, (h * c - w * s) / d
    return max(1, int(iw + 1e-6)), max(1, int(ih + 1e-6))


def curves(edit) -> list:
    """Three tables (red, green, blue) with 256 values each. With v from 0 to 1 and every step cut to 0..1:
        warmth    t = warmth/100; red v*(1+0.2t), green v*(1-0.1|t|), blue v*(1-0.2t)
        light     v ** (2 ** (-light/100))
        contrast  (v-0.5)*(1+contrast/200) + 0.5
        result    floor(v*255 + 0.5)"""
    t, power, slope = edit["warmth"] / 100, 2 ** (-edit["light"] / 100), 1 + edit["contrast"] / 200
    return [[int(min(1, max(0, (min(1, i / 255 * gain) ** power - 0.5) * slope + 0.5)) * 255 + 0.5) for i in range(256)]
            for gain in (1 + 0.2 * t, 1 - 0.1 * abs(t), 1 - 0.2 * t)]


def matrix(colour: float) -> tuple:
    """Three rows of (red, green, blue, 0) for the colour strength, the same as CSS saturate(1 + colour/100).
    It is applied to the rounded result of curves()."""
    s = 1 + colour / 100
    grey = (0.213, 0.715, 0.072)
    return tuple(v for row in range(3) for v in
                 (*(g * (1 - s) + (s if row == col else 0) for col, g in enumerate(grey)), 0.0))


# ---------- pictures ----------
def _rgb(img):
    """RGB from any mode without transparency. CMYK and grey go through their own colour profile if they have one."""
    icc, source = img.info.get("icc_profile"), None
    try:
        if img.mode == "LAB":
            source = ImageCms.createProfile("LAB")
        elif icc and icc[16:20] == {"CMYK": b"CMYK", "L": b"GRAY"}.get(img.mode):
            source = ImageCms.ImageCmsProfile(io.BytesIO(icc))
        if source:
            out = ImageCms.profileToProfile(img, source, ImageCms.createProfile("sRGB"), outputMode="RGB")
            out.info.pop("icc_profile", None)
            return out
    except (ImageCms.PyCMSError, OSError, ValueError):
        pass  # damaged profile
    return img.convert("RGB")


def _plain(img, need_rgb=False):
    """The picture as (L or RGB, alpha or None), 8 bits per channel, with a colour profile only if it still fits."""
    if img.mode.startswith("I") or img.mode == "F":
        if img.mode not in ("I", "F", "I;16"):
            img = img.convert("I")
        high = img.getextrema()[1]
        top = 1 if img.mode == "F" and high <= 1 else 255 if img.mode == "F" and high <= 255 else max(65535, high)
        img = img.point(lambda v: v * (255 / top) + 0.5).convert("L")
        img.info.pop("transparency", None)  # a 16-bit value, means nothing any more
    elif img.has_transparency_data:
        img = img.convert("LA" if img.mode in ("1", "L", "LA", "La") else "RGBA")
    elif img.mode == "1":
        img = img.convert("L")
    alpha = None
    if img.mode in ("LA", "RGBA"):
        alpha = img.getchannel("A")
        img = img.convert(img.mode[:-1])
    if img.mode not in ("L", "RGB") or (need_rgb and img.mode == "L"):
        img = _rgb(img)
    if (img.info.get("icc_profile") or b"")[16:20] != (b"GRAY" if img.mode == "L" else b"RGB "):
        img.info.pop("icc_profile", None)
    return img, alpha


def _upright(img):
    img.load()
    try:
        return ImageOps.exif_transpose(img)
    except Exception:  # damaged camera data: show it as it is stored
        return img.copy()


def _shape(img, e):
    if e["rotate"]:
        img = img.transpose(_TURN[e["rotate"]])
    if e["flip"]:
        img = img.transpose(_T.FLIP_LEFT_RIGHT)
    w, h = img.size
    if e["straighten"]:
        a = math.radians(e["straighten"])
        s, c, (iw, ih) = math.sin(a), math.cos(a), inner_size(w, h, e["straighten"])
        img = img.transform((iw, ih), Image.Transform.AFFINE, (  # for each new pixel, where it was before
            c, s, (w - c * iw - s * ih) / 2, -s, c, (h + s * iw - c * ih) / 2), Image.Resampling.BICUBIC)
        w, h = iw, ih
    if e["crop"] != NEUTRAL["crop"]:
        x, y, cw, ch = e["crop"]
        left, top = min(w - 1, int(x * w + 0.5)), min(h - 1, int(y * h + 0.5))
        img = img.crop((left, top, max(left + 1, min(w, int((x + cw) * w + 0.5))),
                        max(top + 1, min(h, int((y + ch) * h + 0.5)))))
    return img


def apply(img, edit):
    """A new picture with the edit applied; `img` stays as it is. The result is L, LA, RGB or RGBA with 8 bits per
    channel. An EXIF orientation in `img` is applied first, so it must not be applied again to the result."""
    e = check(edit)
    img, alpha = _plain(_upright(img), need_rgb=e["warmth"] != 0)
    if alpha is not None and e["straighten"]:  # together, so that hidden colours don't bleed into the edges
        img.putalpha(alpha)
        img = _shape(img, e)
        alpha = img.getchannel("A")
        img = img.convert(img.mode[:-1])
    else:
        img = _shape(img, e)
        alpha = alpha and _shape(alpha, e)
    if e["light"] or e["contrast"] or e["warmth"]:
        r, g, b = curves(e)
        img = img.point(r if img.mode == "L" else r + g + b)
    if e["colour"] and img.mode == "RGB":
        img = img.convert("RGB", matrix(e["colour"]))
    if alpha is not None:
        img.putalpha(alpha)
    return img


def auto(img) -> dict:
    """A gentle suggestion for light, contrast and warmth. All zero for a picture that is fine already."""
    img, alpha = _plain(img.copy(), need_rgb=True)
    size = tuple(max(1, round(v * min(1, 128 / max(img.size)))) for v in img.size)
    px = list(img.resize(size, Image.Resampling.BOX).getdata())
    if alpha is not None:
        px = [p for p, a in zip(px, alpha.resize(size, Image.Resampling.BOX).getdata()) if a > 127]
    lum = sorted((0.213 * r + 0.715 * g + 0.072 * b) / 255 for r, g, b in px)
    if not lum:
        return check({})
    low, high = lum[len(lum) // 50], lum[-1 - len(lum) // 50]  # without the darkest and brightest 2 %
    if high - low < 0.02:  # one flat colour says nothing
        return check({})
    mean = min(0.98, max(0.02, sum(lum) / len(lum)))
    aim = min(0.62, max(0.36, mean))  # anything in between is left alone
    light = min(40, max(-30, -60 * math.log2(math.log(aim) / math.log(mean))))
    power = 2 ** (-light / 100)
    span = high ** power - low ** power
    contrast = min(40, max(0, 120 * (0.7 / max(span, 0.1) - 1)))
    warmth, greyish = 0, [(r, b) for r, g, b in px if max(r, g, b) - min(r, g, b) < 60 and 40 < g < 230]
    if len(greyish) >= len(px) / 4:  # a tint on things that are nearly grey is the light, not the subject
        red, blue = sum(p[0] for p in greyish), sum(p[1] for p in greyish)
        tint = (red - blue) / (red + blue)
        warmth = -math.copysign(min(25, max(0, abs(tint) - 0.04) * 250), tint)
    return check({"light": round(light), "contrast": round(contrast), "warmth": round(warmth)})


# ---------- saving ----------
# Description, make, model, resolution, software, date, artist, copyright, Windows title/comment/author/tags/subject,
# rating. The rest describes how the old file was stored. The embedded thumbnail is never written by Pillow.
_KEEP = {270, 271, 272, 282, 283, 296, 305, 306, 315, 33432, *range(0x9C9B, 0x9CA0), 0x4746, 0x4749}
_EXIF, _GPS, _MAKER_NOTE, _INTEROP = 0x8769, 0x8825, 0x927C, 0xA005


def _exif(old, size, limit) -> bytes:
    """The camera data for the new file. If something in it is damaged or too big, as much as can be written."""
    def build(main, wanted):
        new = Image.Exif()
        for tag, v in old.items():
            if tag in main:
                new[tag] = v
        details = {t: v for t, v in old.get_ifd(_EXIF).items() if wanted(t)}
        if details:
            if 0xA002 in details or 0xA003 in details:
                details[0xA002], details[0xA003] = size
            new.get_ifd(_EXIF).update(details)
        if gps := old.get_ifd(_GPS):
            new.get_ifd(_GPS).update(gps)
        if not details and not gps and not len(new):
            return b""
        new[274] = 1
        return new.tobytes()

    for main, wanted in ((_KEEP, lambda t: t != _INTEROP), (_KEEP, lambda t: t not in (_INTEROP, _MAKER_NOTE)),
                         ({271, 272, 306}, lambda t: t in (36867, 36868, 36880, 36881))):  # the last: only dates
        try:
            data = build(main, wanted)
        except Exception:  # Pillow raises nearly anything for odd values
            continue
        if len(data) <= limit:
            return data
    return b""


def _render(path: str, edit: dict) -> tuple:
    """(file content, extension, (width, height)) of the edited copy."""
    ext = os.path.splitext(path)[1]
    if ext.lower() == ".dng":
        raise ValueError("Raw pictures (DNG) can't be edited here")
    with open(path, "rb") as f:
        try:
            img = Image.open(f)
        except UnidentifiedImageError:
            raise ValueError(f"This picture can't be opened here ({ext[1:].upper() or 'no type'})") from None
        with img:
            # MPO is a JPEG with a second picture behind it (depth, other lens); the first one is the photo
            if img.format != "MPO" and getattr(img, "n_frames", 1) > 1:
                raise ValueError("Animated pictures and files with several pages can't be edited")
            try:
                old = img.getexif()
                old.get_ifd(_EXIF), old.get_ifd(_GPS)  # read now, some formats close the file after loading
            except Exception:
                old = Image.Exif()
            try:
                img.load()
            except (OSError, SyntaxError, ValueError) as e:
                raise ValueError("This picture is damaged and can't be edited") from e
            out = apply(img, edit)
            kind = img.format
    if out.mode in ("LA", "RGBA") and out.getchannel("A").getextrema()[0] == 255:
        out = out.convert(out.mode[:-1])  # nothing is see-through
    png = kind == "PNG" or out.mode in ("LA", "RGBA") or max(out.size) > JPEG_MAX
    icc, buf = out.info.get("icc_profile"), io.BytesIO()
    if png:
        out.save(buf, "PNG", icc_profile=icc, exif=_exif(old, out.size, 1 << 24))
    else:
        out.save(buf, "JPEG", quality=95, subsampling=0, icc_profile=icc, exif=_exif(old, out.size, 65533))
    if ext.lower() not in ((".png",) if png else (".jpg", ".jpeg")):
        ext = ".png" if png else ".jpg"
    return buf.getvalue(), ext, out.size


def editable(path) -> bool:
    """Can this kind of picture be edited here? Goes by the file type only."""
    ext = os.path.splitext(path)[1].lower()
    return ext != ".dng" and ext in Image.registered_extensions()


def _patient(fn, *args):
    """Virus scanners and OneDrive often hold a new file open for a moment."""
    for wait in (0.05, 0.1, 0.2, 0.4, 0.8, None):
        try:
            return fn(*args)
        except PermissionError as e:
            if wait is None or getattr(e, "winerror", None) not in (5, 32, 33):
                raise
            time.sleep(wait)


def _own_key(conn, tmp: str, st, hidden, trusted, date) -> tuple:
    """Give the file the original's time and store its marks. Returns (key, whether a row was added). If another file
    already has this key, the time moves by a moment, otherwise the marks of that file would also count for this one."""
    for later in (0, 0.02, 0.04, 0.06, 2, 4, 6):  # some disks only store every second second
        os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns + int(later * 1e9)))
        new = os.stat(tmp)
        key = conn.execute(f"SELECT {marks.KEY} FROM (SELECT ? AS size, ? AS mtime) AS files",
                           (new.st_size, new.st_mtime)).fetchone()[0]
        if not conn.execute(f"""SELECT 1 FROM marks WHERE key=? UNION ALL
                                SELECT 1 FROM files WHERE size=? AND {marks.KEY}=?""", (key, new.st_size, key)).fetchone():
            if not (hidden or trusted or date):
                return key, False
            added = conn.execute("INSERT OR IGNORE INTO marks(key, hidden, trusted, date) VALUES (?,?,?,?)",
                                 (key, hidden or 0, trusted or 0, date)).rowcount
            conn.commit()
            if added:  # otherwise another window took it just now
                return key, True
    raise ValueError("There are too many copies of this photo with the same edit")


def _to_final_name(tmp: str, folder: str, stem: str, ext: str) -> str:
    stem = re.sub(r" \(edited(?: \d+)?\)$", "", stem)  # editing a copy again counts on
    for n in itertools.count(1):
        dst = os.path.join(folder, f"{stem} (edited{f' {n}' if n > 1 else ''}){ext}")
        if os.path.lexists(dst):
            continue
        try:
            _patient(os.rename, tmp, dst)  # on Windows this never replaces a file, also not one that appeared just now
            return dst
        except FileExistsError:
            continue


def _write(conn, row, st, data: bytes, size, ext: str) -> str:
    """Write the new file next to the original, check it and give it its marks and its name. Returns its path."""
    folder, name = os.path.split(row["path"])
    tmp = os.path.join(folder, f"{name}.{os.getpid()}.{threading.get_ident()}.pvtmp")
    key = dst = None
    added = False
    try:
        with open(tmp, "xb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        with open(tmp, "rb") as f:
            if f.read() != data:
                raise OSError("the written file differs")
        with Image.open(tmp) as img:
            img.load()
            if img.size != size:
                raise OSError("the written picture has the wrong size")
        date = row["date"] or (row["date_taken"] if row["date_src"] == "manual" else None)
        # the marks come before the file appears, so a hidden photo never shows up
        key, added = _own_key(conn, tmp, st, row["hidden"], row["trusted"], date)
        dst = _to_final_name(tmp, folder, os.path.splitext(name)[0], ext)
        return dst
    except OSError as e:
        if e.errno == errno.ENOSPC or getattr(e, "winerror", None) in (39, 112):
            raise OSError("The disk is full. Nothing was saved.") from e
        if getattr(e, "winerror", None) in (32, 33):
            raise OSError("Another program is holding the new file. Nothing was saved. Try again in a moment.") from e
        if e.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
            raise OSError("This folder can't be written to. Nothing was saved.") from e
        raise OSError(f"The copy could not be saved: {e.strerror or e}") from e
    finally:
        if dst is None:
            try:
                _patient(os.remove, tmp)
            except OSError:
                pass  # never created, or still in use: the scanner skips .pvtmp files
            if added:
                conn.execute("DELETE FROM marks WHERE key=?", (key,))
                conn.commit()


def save_copy(conn, settings, file_id, edit) -> str:
    """Save the edited photo as a new file next to the original and return its path. The original is only read.

    JPEG and PNG stay what they are; other kinds become JPEG, or PNG if they are partly transparent. Camera data and
    colour profile are kept, 16-bit pictures become 8-bit. Of a motion photo only the still picture is saved, and
    an HDR gain map or depth picture is left out. XMP is dropped, because it describes exactly these extras.
    A corrected date and "hidden" carry over to the copy, "favourite" does not."""
    edit = check(edit)
    row = conn.execute(f"""SELECT files.path, files.kind, files.date_taken, files.date_src, m.hidden, m.trusted, m.date, {marks.ROUGH} AS rough
                           FROM files LEFT JOIN marks m ON m.key={marks.KEY} WHERE files.id=?""", (int(file_id),)).fetchone()
    if row is None:
        raise LookupError("That photo is not there any more")
    if row["kind"] != "image":
        raise ValueError("Only photos can be edited, not videos or other files")
    src = row["path"]
    if not os.path.isfile(src):
        raise LookupError("The original file is not there any more")
    try:
        st = os.stat(src)
        data, ext, size = _render(src, edit)
        now = os.stat(src)
    except MemoryError:
        raise ValueError("This picture is too large to edit here") from None
    except OSError as e:
        raise OSError(f"The original can't be read: {e.strerror or e}") from e
    if (now.st_size, now.st_mtime_ns) != (st.st_size, st.st_mtime_ns):
        raise ValueError("The original was just changed by another program. Try again.")

    with _saving:
        dst = _write(conn, row, st, data, size, ext)
        scanner.index_paths([dst], settings, conn)
        if row["date_taken"] and row["date_src"] != "mtime":  # e.g. the date was in a name that reads differently now
            conn.execute(f"""INSERT INTO marks(key, date) SELECT {marks.KEY}, ? FROM files WHERE path=? AND date_taken<>?
                             ON CONFLICT(key) DO UPDATE SET date=excluded.date""", (row["date_taken"], dst, row["date_taken"]))
            marks.apply_dates(conn)
        if row["rough"]:
            conn.execute(f"INSERT OR IGNORE INTO rough_dates(key, date) SELECT {marks.KEY}, date_taken FROM files WHERE path=?", (dst,))
        db.new_op(conn, "edit", f"Saved an edited copy: {os.path.basename(dst)}", False)
        conn.commit()
    return dst
