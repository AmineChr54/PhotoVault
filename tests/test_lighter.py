import os
import shutil
import subprocess
import threading

import pytest
from PIL import Image

from photovault.core import dates, hashing, lighter, originals


def noisy(path, size=(1600, 1200), quality=97, date="2026:05:10 14:00:00", extra=b""):
    ex = Image.Exif()
    ex.get_ifd(0x8769)[36867] = date
    ex[274], ex[272] = 6, "Pixel 9"
    Image.merge("RGB", [Image.effect_noise(size, 40) for _ in range(3)]).save(path, "JPEG", quality=quality, exif=ex)
    with open(path, "ab") as f:
        f.write(extra)
    return str(path)


def test_photo_gets_smaller_and_keeps_its_details(tmp_path):
    src = noisy(tmp_path / "a.jpg")
    os.utime(src, (1_700_000_000, 1_700_000_000))
    raw = open(src, "rb").read()
    dst = str(tmp_path / "out" / "a.jpg")
    r = lighter.copy(src, dst)
    assert r["lighter"] and r["after"] < r["before"] * lighter.WORTH_IT
    assert dates.image_info(dst) == dates.image_info(src)
    with Image.open(dst) as im:
        assert im.getexif()[274] == 6  # still the right way up
    assert os.path.getmtime(dst) == 1_700_000_000 and open(src, "rb").read() == raw
    assert os.listdir(tmp_path / "out") == ["a.jpg"]


@pytest.mark.parametrize("case,why", [("motion", "motion photo"), ("small", "would save too little"), ("broken", "could not"),
                                      ("text", "kind of file")])
def test_original_is_kept_exactly_when_in_doubt(tmp_path, case, why):
    src = str(tmp_path / ("a.txt" if case == "text" else "a.jpg"))
    if case == "motion":
        noisy(src, extra=b"MotionPhoto" + os.urandom(5000))
    elif case == "small":
        noisy(src, quality=60)
    else:
        open(src, "wb").write(b"\xff\xd8 not really a photo" * 100)
    dst = str(tmp_path / "out" / os.path.basename(src))
    r = lighter.copy(src, dst)
    assert not r["lighter"] and why in r["why"] and r["after"] == r["before"]
    assert open(dst, "rb").read() == open(src, "rb").read()


def test_never_overwrites_and_cancel_leaves_nothing(tmp_path):
    src = noisy(tmp_path / "a.jpg", quality=60)
    dst = tmp_path / "out" / "a.jpg"
    stop = threading.Event()
    stop.set()
    with pytest.raises(InterruptedError):
        lighter.copy(src, str(dst), stop)
    assert os.listdir(dst.parent) == []
    dst.write_bytes(b"mine")
    with pytest.raises(FileExistsError):
        lighter.copy(src, str(dst))
    assert dst.read_bytes() == b"mine"


def _clip(path, *extra, size="1280x720"):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=30:duration=2", "-f", "lavfi",
                    "-i", "sine=duration=2", "-c:v", "libx264", "-qp", "8", "-c:a", "aac", "-metadata",
                    "creation_time=2026-05-10T14:00:00Z", *extra, str(path)], check=True)
    return str(path)


def _has_av1():
    if not shutil.which("ffmpeg"):
        return False
    return subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=0.2", "-c:v",
                           "av1_amf", "-f", "null", "-"], capture_output=True).returncode == 0


@pytest.mark.skipif(not _has_av1(), reason="needs ffmpeg and an AMD chip with AV1")
@pytest.mark.parametrize("size,codec", [("1280x720", "av1"), ("1920x1080", "hevc")])
def test_video_gets_smaller_and_keeps_length_sound_and_date(tmp_path, size, codec):
    src = _clip(tmp_path / "v.mp4", size=size)
    r = lighter.copy(src, str(tmp_path / "out" / "v.mp4"))
    assert r["lighter"], r
    a, b = lighter._probe(src), lighter._probe(str(tmp_path / "out" / "v.mp4"))
    assert b["codec"] == codec and b["audio"] == 1 and b["size"] == a["size"] and b["created"] == a["created"]
    assert dates.mp4_created(str(tmp_path / "out" / "v.mp4")) == dates.mp4_created(src)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
@pytest.mark.parametrize("extra", [("-vf", "setparams=color_trc=arib-std-b67"), ("-pix_fmt", "yuv420p10le")])
def test_hdr_video_is_kept(tmp_path, extra):
    src = _clip(tmp_path / "v.mp4", *extra)
    r = lighter.copy(src, str(tmp_path / "out" / "v.mp4"))
    assert not r["lighter"] and r["why"] == "HDR video" and r["after"] == r["before"]


@pytest.mark.skipif(not _has_av1(), reason="needs ffmpeg and an AMD chip with AV1")
def test_portrait_4k_keeps_its_exact_size(tmp_path):
    flat = _clip(tmp_path / "flat.mp4", size="3840x2160")
    src = str(tmp_path / "v.mp4")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-display_rotation", "90", "-i", flat, "-c", "copy", src], check=True)
    r = lighter.copy(src, str(tmp_path / "out" / "v.mp4"))
    assert r["lighter"], r
    assert lighter._probe(str(tmp_path / "out" / "v.mp4"))["size"] == lighter._probe(src)["size"] == (2160, 3840)


def _with(path, xmp=b"", comment=b"", extra=b""):
    noisy(path)
    with Image.open(path) as im:
        im.load()
        im.save(path, "JPEG", quality=97, exif=im.info["exif"], xmp=xmp, comment=comment, extra=extra)
    return str(path)


def _xmp(attributes, inner=""):
    return (f"<x:xmpmeta xmlns:x='adobe:ns:meta/'><rdf:RDF xmlns:rdf='http://www.w3.org/1999/02/22-rdf-syntax-ns#'>"
            f"<rdf:Description xmlns:xmp='http://ns.adobe.com/xap/1.0/' xmlns:dc='http://purl.org/dc/elements/1.1/' "
            f"xmlns:GPano='http://ns.google.com/photos/1.0/panorama/' xmlns:hdrgm='http://ns.adobe.com/hdr-gain-map/1.0/' "
            f"xmlns:GCamera='http://ns.google.com/photos/1.0/camera/' xmlns:C='http://ns.google.com/photos/1.0/container/' "
            f"xmlns:I='http://ns.google.com/photos/1.0/container/item/' xmlns:tiff='http://ns.adobe.com/tiff/1.0/' {attributes}>"
            f"{inner}</rdf:Description></rdf:RDF></x:xmpmeta>").encode()


@pytest.mark.parametrize("xmp,kept", [
    (_xmp("xmp:Rating='5'"), True), (_xmp("xmp:Rating='0'"), False), (_xmp("GPano:ProjectionType='equirectangular'"), True),
    (_xmp("", "<dc:subject><rdf:Bag><rdf:li>sea</rdf:li></rdf:Bag></dc:subject>"), True), (b"<broken", True),
    (_xmp("tiff:ImageDescription='us'"), True), (_xmp("tiff:Make='x' xmp:CreateDate='2020-01-01'"), False),
    (_xmp("hdrgm:Version='1.0' GCamera:HdrPlusMakernote='x'",
          "<C:Directory><rdf:Seq><rdf:li><C:Item I:Semantic='GainMap'/></rdf:li></rdf:Seq></C:Directory>"), False)])
def test_photos_with_notes_are_kept(tmp_path, xmp, kept):
    src = _with(tmp_path / "a.jpg", xmp)
    assert lighter.shrink(src, str(tmp_path / "b.jpg")) == ("has a rating, keywords or other notes" if kept else "")


def test_notes_in_a_long_description_count(tmp_path):
    def block(xmp):
        data = b"http://ns.adobe.com/xmp/extension/\0" + b"A" * 32 + len(xmp).to_bytes(4) + bytes(4) + xmp
        return b"\xff\xe1" + (len(data) + 2).to_bytes(2) + data
    for xmp, kept in ((_xmp("GCamera:HdrPlusMakernote='x'"), False), (_xmp("GPano:ProjectionType='x'"), True)):
        src = _with(tmp_path / "a.jpg", extra=block(xmp))
        assert bool(lighter.shrink(src, str(tmp_path / "b.jpg"))) == kept


def test_a_lighter_photo_says_what_it_was_made_from(tmp_path):
    src, dst = _with(tmp_path / "a.jpg", comment=b"by the sea"), str(tmp_path / "b.jpg")
    assert lighter.shrink(src, dst) == "" and originals.read_marker(src) is None
    assert originals.read_marker(dst) == (hashing.full_hash(src), os.path.getsize(src), True)
    with Image.open(dst) as im:
        assert im.info["comment"] == b"by the sea"
    with open(dst, "ab") as f:
        f.write(b"x")
    assert originals.read_marker(dst).intact is False


@pytest.mark.skipif(not _has_av1(), reason="needs ffmpeg and an AMD chip with AV1")
@pytest.mark.parametrize("ext", [".mp4", ".mov"])
def test_a_lighter_video_says_what_it_was_made_from(tmp_path, ext):
    src, dst = _clip(tmp_path / f"a{ext}", "-metadata", "comment=by the sea"), str(tmp_path / f"b{ext}")
    assert lighter.shrink(src, dst) == "" and originals.read_marker(src) is None
    assert originals.read_marker(dst) == (hashing.full_hash(src), os.path.getsize(src), True)
    assert lighter._probe(dst)["comment"].startswith("by the sea")


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_video_with_extra_tracks_is_kept(tmp_path):
    (tmp_path / "s.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nhello\n")
    src = str(tmp_path / "b.mp4")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", _clip(tmp_path / "a.mp4"), "-i", str(tmp_path / "s.srt"), "-map", "0",
                    "-map", "1", "-c", "copy", "-c:s", "mov_text", src], check=True)
    assert lighter.shrink(src, str(tmp_path / "c.mp4")) == "has extra tracks"


@pytest.mark.skipif(not _has_av1(), reason="needs ffmpeg and an AMD chip with AV1")
def test_a_damaged_video_that_would_lose_pictures_is_kept(tmp_path):
    src = _clip(tmp_path / "a.mp4", "-g", "30")
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time,pos,size", "-of",
                          "csv=p=0", src], capture_output=True, text=True, check=True).stdout.split()
    with open(src, "r+b") as f:
        for at, size, pos in (x.split(",")[:3] for x in out):
            if float(at) >= 1.5:  # the sound is still complete, so the length looks right
                f.seek(int(pos))
                f.write(bytes(int(size)))
    assert lighter.shrink(src, str(tmp_path / "b.mp4")) == "check failed"
