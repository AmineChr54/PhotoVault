"""Answers are kept until something is written, and learning happens in a process of its own."""
import json
import os
import sqlite3
import threading
import time

from photovault.ai import learn, people, store, think
from photovault.core import config
from photovault.web import thumbs
from photovault.web.answers import Answers


def db(path):
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE t (x)")
    c.commit()
    return c


def test_an_answer_is_kept_until_something_is_written(tmp_path):
    files, ai, made = db(tmp_path / "a.db"), db(tmp_path / "b.db"), []
    a = Answers(str(tmp_path / "a.db"), str(tmp_path / "b.db"))
    ask = lambda key="k", **more: a.get(key, lambda: made.append(key) or str(len(made)).encode(), **more)
    assert ask() == ask() == b"1" and a.old() == []
    ai.execute("INSERT INTO t VALUES (1)")
    assert ask() == b"1"  # not saved yet
    ai.commit()
    assert a.old() == ["k"] and ask() == ask() == b"2"
    assert ask("only files", ai=False) == b"3"
    ai.execute("INSERT INTO t VALUES (2)")
    ai.commit()
    assert ask("only files", ai=False) == b"3" and a.old() == ["k"]
    files.execute("INSERT INTO t VALUES (1)")
    files.commit()
    assert ask("only files", ai=False) == b"4"
    a.LONGEST = 0
    assert ask("only files", ai=False) == b"5"
    for n in range(a.MOST + 5):
        ask(n)
    assert len(a.kept) == a.MOST
    a.close()


def test_what_is_written_while_it_is_worked_out_counts(tmp_path):
    files = db(tmp_path / "a.db")
    a = Answers(str(tmp_path / "a.db"), str(tmp_path / "none.db"))

    def make():
        files.execute("INSERT INTO t VALUES (1)")
        files.commit()
        return b"old"
    assert a.get("k", make) == b"old" and a.get("k", lambda: b"new") == b"new"
    assert not (tmp_path / "none.db").exists()
    a.close()


def test_two_who_ask_at_once_are_answered_once(tmp_path):
    db(tmp_path / "a.db")
    a, made = Answers(str(tmp_path / "a.db"), str(tmp_path / "none.db")), []
    those = [threading.Thread(target=a.get, args=("k", lambda: (time.sleep(.2), made.append(1), b"x")[2])) for _ in range(4)]
    [t.start() for t in those]
    [t.join() for t in those]
    assert made == [1]
    a.close()


def test_best_faces_are_the_first_of_each_person(tmp_path):
    c = store.connect(tmp_path / "ai.db")
    for n, (person, score, manual, rejected) in enumerate([(1, .9, 0, 0), (1, .5, 1, 0), (1, .99, 1, 1), (2, None, 0, 0), (2, .7, 0, 0), (None, .9, 0, 0)]):
        c.execute("INSERT INTO face(hash, score, emb, person_id, manual, rejected) VALUES (?,?,x'',?,?,?)", (str(n), score, person, manual, rejected))
    got = people.best_faces(c)
    assert got == {1: 2, 2: 5} == {p: people.person_faces(c, p, 1)[0] for p in (1, 2)}
    c.close()


def test_learning_in_another_process(tmp_path, monkeypatch):
    c, said = store.connect(tmp_path / "ai.db"), []
    learn.ready(c)
    c.commit()
    here = learn.think
    monkeypatch.setattr(learn, "think", lambda *_: 1 / 0)  # it is not needed here
    assert think.apart(c, lambda at, text: said.append((at, text))) is None and said[0][0] == 0 and said[0][1]  # nothing to learn from
    monkeypatch.setattr(think.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(OSError()))
    monkeypatch.setattr(learn, "think", lambda *_: "here")
    assert think.apart(c) == "here"
    monkeypatch.setattr(learn, "think", here)
    assert json.dumps(learn.think(c)) == "null"
    c.close()


def test_previews_that_are_there(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "APP_DIR", str(tmp_path))
    assert thumbs.made() == set()
    row = {"name": "A.jpg", "size": 3, "mtime": 5.}
    os.makedirs(os.path.dirname(thumbs.cache_path(row)))
    open(thumbs.cache_path(row), "w").close()
    assert thumbs.made() == {os.path.basename(thumbs.cache_path(row))}
