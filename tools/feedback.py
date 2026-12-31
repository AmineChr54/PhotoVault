"""Read the notes the user left with the Feedback button (kept only on this PC).

    python tools/feedback.py            list open notes, with voice messages turned into text locally
    python tools/feedback.py done ID    remove a note once it is dealt with

Speech to text runs offline in its own environment (%LOCALAPPDATA%\\PhotoVault\\speech, package faster-whisper)."""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from photovault.core import feedback  # noqa: E402

SPEECH = os.path.join(os.environ.get("LOCALAPPDATA", ""), "PhotoVault", "speech", "Scripts", "python.exe")
CODE = """
import sys
from faster_whisper import WhisperModel
m = WhisperModel("medium", device="cpu", compute_type="int8", cpu_threads=6, local_files_only=True)
for p in sys.argv[1:]:
    parts, info = m.transcribe(p, vad_filter=True)
    print(f"[{info.language}] " + " ".join(s.text.strip() for s in parts), flush=True)
"""


def main(args):
    if args[:1] == ["done"]:
        for nid in args[1:]:
            feedback.remove(nid)
            print("removed", nid)
        return
    notes = feedback.listing()
    voices = [os.path.join(feedback.folder(), n["id"], f) for n in notes for f in n["files"] if f.startswith("voice")]
    said = {}
    if voices and os.path.isfile(SPEECH):
        r = subprocess.run([SPEECH, "-I", "-X", "utf8", "-c", CODE, *voices], capture_output=True, text=True, encoding="utf-8")
        if r.returncode:
            print("speech to text failed:", r.stderr.strip().splitlines()[-1:])
        said = dict(zip(voices, r.stdout.splitlines()))
    for n in notes:
        print(f"== {n['id']}  page: {n['page']}  version: {n['version']}\n{n['text']}")
        if n.get("photo"):
            print("   about the photo:", "  ".join(f"{k}={v}" for k, v in n["photo"].items()))
        for f in n["files"]:
            p = os.path.join(feedback.folder(), n["id"], f)
            print(f"   {p}" + (f"\n   said: {said.get(p, '(not transcribed)')}" if f.startswith("voice") else ""))
    print(f"{len(notes)} open notes")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main(sys.argv[1:])
