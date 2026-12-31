import json
import os

import pytest

from photovault.core import config, feedback

PNG, WEBM = b"\x89PNG\r\n\x1a\n" + b"x" * 50, b"\x1a\x45\xdf\xa3" + b"y" * 50


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "APP_DIR", tmp_path)
    return tmp_path


def test_save_list_remove(home):
    assert feedback.listing() == []
    nid = feedback.save(" Bigger photos ", "photos", "1.0", [PNG, PNG], WEBM)
    n = feedback.listing()[0]
    assert (n["id"], n["text"], n["page"]) == (nid, "Bigger photos", "photos")
    assert n["files"] == ["screenshot-1.png", "screenshot-2.png", "voice.webm"]
    assert (home / "feedback" / nid / "voice.webm").read_bytes() == WEBM
    feedback.remove(nid)
    assert feedback.listing() == [] and os.listdir(home / "feedback") == []


def test_empty_or_odd_content_is_refused(home):
    for args in ({"text": "  "}, {"text": "x", "pictures": [b"MZ not a picture"]}, {"text": "x", "voice": PNG}):
        with pytest.raises(ValueError):
            feedback.save(**args)
    assert not (home / "feedback").exists()


def test_remove_only_touches_its_own_notes(home):
    (home / "library.db").write_text("x")
    for bad in ("..", "../feedback", "", "C:\\Windows"):
        with pytest.raises(ValueError):
            feedback.remove(bad)
    nid = feedback.save("a")
    (home / "feedback" / nid / "mine.txt").write_text("keep")
    with pytest.raises(OSError):
        feedback.remove(nid)
    assert (home / "feedback" / nid / "mine.txt").exists() and (home / "library.db").exists()


def test_half_written_note_is_not_listed(home):
    nid = feedback.save("a")
    (home / "feedback" / nid / "note.json").write_text('{"text"')
    assert feedback.listing() == []
    assert json.dumps(feedback.listing()) == "[]"
