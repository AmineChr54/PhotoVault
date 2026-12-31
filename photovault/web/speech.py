"""Speech to text on this PC, for spoken captions and feedback. Needs the optional environment in
%LOCALAPPDATA%\\PhotoVault\\speech (faster-whisper with the medium model); nothing is sent anywhere."""
import os
import subprocess

PYTHON = os.path.join(os.environ.get("LOCALAPPDATA", ""), "PhotoVault", "speech", "Scripts", "python.exe")
CODE = """
import io, sys
from faster_whisper import WhisperModel
m = WhisperModel("medium", device="cpu", compute_type="int8", cpu_threads=6, local_files_only=True)
for p in sys.argv[1:] or [io.BytesIO(sys.stdin.buffer.read())]:
    try:
        parts, info = m.transcribe(p, vad_filter=True)
        print(f"[{info.language}] " + " ".join(s.text.strip() for s in parts), flush=True)
    except Exception:  # one bad recording does not stop the others
        print("[?] ", flush=True)
"""


def available() -> bool:
    return os.path.isfile(PYTHON)


def _run(args, sound=None) -> list[str]:
    try:
        r = subprocess.run([PYTHON, "-I", "-X", "utf8", "-c", CODE, *args], input=sound, capture_output=True,
                           stdin=subprocess.DEVNULL if sound is None else None, timeout=600 * max(1, len(args)),
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as e:
        raise RuntimeError("Speech to text took too long") from e
    if r.returncode:
        raise RuntimeError("Speech to text failed: " + (r.stderr.decode("utf-8", "replace").strip().splitlines() or ["unknown"])[-1])
    return r.stdout.decode("utf-8", "replace").splitlines()


def transcribe(paths) -> list[str]:
    """One line per recording, starting with the language: "[en] Our first snow"."""
    return _run(paths)


def text_of(sound: bytes) -> str:
    """The words in one recording, without the language mark. The recording is never written to disk."""
    if not available():
        raise ValueError("Speech to text is not set up on this PC")
    return (_run([], sound) or [""])[0].partition("] ")[2].strip()
