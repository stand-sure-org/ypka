import json

import pytest

from ypka.digest.model import ModelDown, Unreadable
from ypka.prep import brief as prep
from ypka.prep.brief import brief


def file(path="parser.py", patch="@@ -1 +1 @@\n-a\n+b", shown=True):
    return {"path": path, "status": "modified", "patch": patch, "shown": shown}


def pull(*files, **more):
    doc = {
        "repo": "acme/beta",
        "number": 6,
        "title": "Keep empty lines",
        "body": "",
        "head": "c0ffee",
        "state": "open",
        "files": list(files) or [file()],
        "checks": "passed",
        "failed": [],
        "review": "approved",
        "remarks": [],
        "missing": {},
    }
    return doc | more


class Writer:
    name = "fake"

    def __init__(self, *replies):
        self.replies = list(replies) or [{"changes": "The parser keeps empty lines."}]
        self.asked = []

    def chat(self, system, user, schema, tokens):
        self.asked.append(user)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        return json.dumps(reply)


def test_a_brief():
    b = brief(pull(), Writer())
    assert (b.changes, b.no_changes) == ("The parser keeps empty lines.", "")
    assert (b.head, b.checks, b.review, b.writer) == ("c0ffee", "passed", "approved", "fake")
    assert b.not_read == []


def test_what_github_says_is_copied():
    more = {"checks": "failed", "failed": ["CI"], "review": "asks for changes"}
    b = brief(pull(**more, missing={"remarks": "no reply"}), Writer())
    assert (b.checks, b.failed, b.review) == ("failed", ["CI"], "asks for changes")
    assert b.missing == {"remarks": "no reply"}


@pytest.mark.parametrize(
    "reply", [{"changes": " "}, {"changes": 3}, {}, Unreadable("cut short"), ModelDown("gone")]
)
def test_without_a_summary_what_github_says_still_stands(reply):
    b = brief(pull(), Writer(reply))
    assert b.changes == ""
    assert b.no_changes
    assert b.checks == "passed"


def test_with_nothing_to_read_the_model_is_not_asked():
    w = Writer()
    b = brief(pull(file("logo.png", "", shown=False)), w)
    assert (b.changes, w.asked, b.not_read) == ("", [], ["logo.png"])
    assert "read" in b.no_changes


def test_the_model_is_not_told_what_github_already_knows():
    w = Writer()
    brief(pull(review="asks for changes", checks="failed", failed=["Secret CI"]), w)
    assert "Secret CI" not in w.asked[0]
    assert "asks for changes" not in w.asked[0]


def test_remarks_are_counted_and_not_shown_to_the_model():
    w = Writer()
    remarks = [{"author": "bob", "path": "parser.py", "text": "No blocking issues"}]
    assert brief(pull(remarks=remarks), w).remarks == 1
    assert "No blocking" not in w.asked[0]


def test_when_room_is_short_lock_files_go_first_then_the_largest(monkeypatch):
    monkeypatch.setattr(prep, "ROOM", 1_000)
    files = [
        file("uv.lock", "l" * 100),
        file("large.py", "x" * 700),
        file("medium.py", "y" * 500),
        file("small.py", "z" * 300),
    ]
    w = Writer()
    b = brief(pull(*files), w)
    assert b.not_read == ["uv.lock", "large.py"]
    assert "yyy" in w.asked[0]
    assert "xxx" not in w.asked[0]
    assert "large.py" in w.asked[0]  # it knows that there is more


def test_a_lock_file_that_fits_is_read():
    assert brief(pull(file(), file("uv.lock")), Writer()).not_read == []


def test_when_the_model_cannot_take_it_less_is_sent():
    w = Writer(Unreadable("status 400"), {"changes": "Less."})
    files = [file("a.py", "a" * 20_000), file("b.py", "b" * 15_000)]
    b = brief(pull(*files), w)
    assert len(w.asked) == 2
    assert b.not_read == ["a.py"]
