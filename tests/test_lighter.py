import os
import shutil
import subprocess
import threading

import pytest
from PIL import Image

from photovault.core import dates, lighter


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
