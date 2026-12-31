"""Read the notes the user left with the Feedback button (kept only on this PC).

    python tools/feedback.py            list open notes, with voice messages turned into text locally
    python tools/feedback.py done ID    remove a note once it is dealt with

Speech to text runs offline in its own environment (%LOCALAPPDATA%\\PhotoVault\\speech, package faster-whisper)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from photovault.core import feedback  # noqa: E402
from photovault.web import speech  # noqa: E402


def main(args):
    if args[:1] == ["done"]:
        for nid in args[1:]:
            feedback.remove(nid)
            print("removed", nid)
        return
    notes = feedback.listing()
    voices = [os.path.join(feedback.folder(), n["id"], f) for n in notes for f in n["files"] if f.startswith("voice")]
    said = {}
    if voices and speech.available():
        try:
            said = dict(zip(voices, speech.transcribe(voices)))
        except (RuntimeError, OSError) as e:
            print(e)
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
