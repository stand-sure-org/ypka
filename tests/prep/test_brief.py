import json

import pytest

from ypka.digest.model import Unreadable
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

    def __init__(self, *replies, **changes):
        good = {
            "changes": "The parser keeps empty lines.",
            "look_at": [{"file": "parser.py", "what": "The limit went up."}],
            "suggestion": "merge",
            "why": "It is small.",
        }
        self.replies = list(replies) or [good | changes]
        self.asked = []

    def chat(self, system, user, schema, tokens):
        self.asked.append(user)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        return json.dumps(reply)


def test_a_brief():
    b = brief(pull(), Writer())
    assert (b.changes, b.suggestion, b.why) == (
        "The parser keeps empty lines.",
        "merge",
        "It is small.",
    )
    assert b.look_at == [("parser.py", "The limit went up.")]
    assert (b.head, b.checks, b.review, b.writer) == ("c0ffee", "passed", "approved", "fake")
    assert (b.held, b.not_read) == ([], [])


@pytest.mark.parametrize(
    ("more", "word"),
    [
        ({"checks": "failed", "failed": ["CI"]}, "CI"),
        ({"checks": "running"}, "running"),
        ({"checks": "unknown", "missing": {"checks": "refused"}}, "not known"),
        ({"review": "asks for changes"}, "changes"),
        ({"review": "unknown", "missing": {"reviews": "no reply"}}, "review"),
        ({"missing": {"files": "only 3 of 4"}}, "3 of 4"),
        ({"missing": {"remarks": "no reply"}}, "remarks"),
        ({"files": [file(), file("big.py", "", shown=False)]}, "big.py"),
        ({"state": "draft"}, "draft"),
        ({"state": "merged"}, "merged"),
    ],
)
def test_merge_is_never_suggested_against_the_facts(more, word):
    b = brief(pull(**more), Writer())
    assert b.suggestion == "look closer"
    assert b.why == ""  # it argued for the merge
    assert word in " ".join(b.held)


def test_another_suggestion_stands_whatever_the_facts():
    b = brief(pull(checks="failed", failed=["CI"]), Writer(suggestion="ask for changes"))
    assert (b.suggestion, b.why) == ("ask for changes", "It is small.")


def test_a_file_that_is_not_in_the_pull_request_is_dropped():
    rows = [{"file": f, "what": "x"} for f in ("invented.py", "parser.py", "unseen.py")]
    b = brief(pull(file(), file("unseen.py", "", shown=False)), Writer(look_at=rows))
    assert [f for f, _ in b.look_at] == ["parser.py"]


@pytest.mark.parametrize("changes", [{"changes": " "}, {"suggestion": "approve"}, {"why": 3}])
def test_a_reply_of_another_form_is_no_brief(changes):
    with pytest.raises(Unreadable):
        brief(pull(), Writer(**changes))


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
    assert b.suggestion == "look closer"


def test_a_lock_file_that_fits_is_read():
    assert brief(pull(file(), file("uv.lock")), Writer()).not_read == []


def test_when_the_model_cannot_take_it_less_is_sent():
    good = json.loads(Writer().chat("", "", {}, 0))
    w = Writer(Unreadable("status 400"), good)
    files = [file("a.py", "a" * 20_000), file("b.py", "b" * 15_000)]
    b = brief(pull(*files), w)
    assert len(w.asked) == 2
    assert b.not_read == ["a.py"]


def test_with_nothing_to_read_there_is_no_brief():
    with pytest.raises(Unreadable):
        brief(pull(file("logo.png", "", shown=False)), Writer())
