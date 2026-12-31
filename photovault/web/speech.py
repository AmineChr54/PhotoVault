"""Speech to text on this PC, for spoken captions and feedback. Needs the optional environment in
%LOCALAPPDATA%\\PhotoVault\\speech (faster-whisper with the medium model); nothing is sent anywhere."""
import os
import subprocess
import tempfile

PYTHON = os.path.join(os.environ.get("LOCALAPPDATA", ""), "PhotoVault", "speech", "Scripts", "python.exe")
CODE = """
import sys
from faster_whisper import WhisperModel
m = WhisperModel("medium", device="cpu", compute_type="int8", cpu_threads=6, local_files_only=True)
for p in sys.argv[1:]:
    parts, info = m.transcribe(p, vad_filter=True)
    print(f"[{info.language}] " + " ".join(s.text.strip() for s in parts), flush=True)
"""


def available() -> bool:
    return os.path.isfile(PYTHON)


def transcribe(paths) -> list[str]:
    """One line per recording, starting with the language: "[en] Our first snow"."""
    r = subprocess.run([PYTHON, "-I", "-X", "utf8", "-c", CODE, *paths], capture_output=True, text=True, encoding="utf-8",
                       timeout=600, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode:
        raise RuntimeError("Speech to text failed: " + (r.stderr.strip().splitlines() or ["unknown"])[-1])
    return r.stdout.splitlines()


def text_of(sound: bytes) -> str:
    """The words in one recording, without the language mark. The recording is removed again."""
    if not available():
        raise ValueError("Speech to text is not set up on this PC")
    fd, p = tempfile.mkstemp(suffix=".webm")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(sound)
        return (transcribe([p]) or [""])[0].partition("] ")[2].strip()
    finally:
        os.remove(p)
