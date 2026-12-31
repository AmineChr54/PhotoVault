"""Small previews, cached on disk. The key does not contain the folder, so moving a photo keeps its preview."""
import os
import shutil
import subprocess
import threading

import xxhash
from PIL import Image, ImageOps

from ..core import config

SIZE = 360
_slots = threading.Semaphore(max(2, (os.cpu_count() or 4) - 2))  # leave room for the window itself
_locks = [threading.Lock() for _ in range(64)]                    # two requests never build the same preview
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def cache_path(row) -> str:
    key = xxhash.xxh3_128_hexdigest(f"{row['name'].lower()}|{row['size']}|{row['mtime']:.0f}")
    return os.path.join(config.APP_DIR, "previews", key[:2], key + ".webp")


def _video_frame(path):
    exe = shutil.which("ffmpeg")
    if not exe:
        return None
    for start in ("1", "0"):  # very short clips have no frame at one second
        try:
            r = subprocess.run([exe, "-v", "error", "-ss", start, "-i", path, "-frames:v", "1", "-vf",
                                f"scale={SIZE * 2}:-2", "-f", "image2pipe", "-c:v", "bmp", "-"],
                               capture_output=True, timeout=20, creationflags=_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if r.returncode == 0 and r.stdout:
            import io
            return Image.open(io.BytesIO(r.stdout))
    return None


def get(row) -> str | None:
    """Path of the preview, built on first use. None if the file can't be shown."""
    out = cache_path(row)
    if os.path.exists(out):
        return out
    with _locks[int(os.path.basename(out)[:2], 16) % len(_locks)], _slots:
        if os.path.exists(out):
            return out
        tmp = f"{out}.{threading.get_ident()}.tmp"
        try:
            os.makedirs(os.path.dirname(out), exist_ok=True)
            img = _video_frame(row["path"]) if row["kind"] == "video" else Image.open(row["path"])
            if img is None:
                return None
            with img:
                img.draft("RGB", (SIZE * 2, SIZE * 2))
                img = ImageOps.exif_transpose(img).convert("RGB")
                ImageOps.fit(img, (SIZE, SIZE), Image.Resampling.BILINEAR, centering=(0.5, 0.4)).save(
                    tmp, "WEBP", quality=78, method=2)
            os.replace(tmp, out)
            return out
        except Exception:  # damaged file: the page shows an empty tile
            if os.path.exists(tmp):
                os.remove(tmp)
            return None
