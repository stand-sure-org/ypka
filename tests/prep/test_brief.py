import json

import pytest

from ypka.digest.model import Unreadable
from ypka.prep import brief as prep
from ypka.prep.brief import Look, brief


def file(path="parser.py", patch=None, shown=True):
    patch = LIMIT if patch is None else patch
    return {"path": path, "status": "modified", "patch": patch, "shown": shown}


LIMIT = (
    "@@ -1,3 +1,3 @@ class Parser:\n def parse(self):\n-    limit = 100\n+    limit = 1000\n+    }"
)


def row(file="parser.py", line="limit = 1000", what="The limit went up."):
    return {"file": file, "line": line, "what": what}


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
            "look_at": [row()],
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
    assert b.look_at == [Look("parser.py", "limit = 1000", "The limit went up.")]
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
    rows = [row(f) for f in ("invented.py", "parser.py", "unseen.py")]
    b = brief(pull(file(), file("unseen.py", "", shown=False)), Writer(look_at=rows))
    assert [look.file for look in b.look_at] == ["parser.py"]


@pytest.mark.parametrize(
    "line",
    [
        "limit = 1000",
        "+    limit = 1000",
        "+limit  =  1000",
        "limit = 10",  # a part of it
        "-    limit = 100",
        "limit = 1000...",
        "`limit = 1000`",
        "\n+    limit = 1000\n+    }",
    ],
)
def test_a_changed_line_may_be_quoted_loosely(line):
    [look] = brief(pull(), Writer(look_at=[row(line=line)])).look_at
    assert look.line in ("limit = 1000", "limit = 100")  # as the file has it


@pytest.mark.parametrize(
    "line",
    [
        "limit = 5000",
        "def parse(self):",  # shown, but not changed
        "@@ -1,3 +1,3 @@ class Parser:",
        "class Parser:",
        "other = 1",  # changed in another file
        "}",
        "limit",
        "",
    ],
)
def test_a_remark_without_a_changed_line_is_dropped(line):
    files = [file(), file("other.py", "@@ -1 +1 @@\n-other = 0\n+other = 1")]
    assert brief(pull(*files), Writer(look_at=[row(line=line)])).look_at == []


def test_a_changed_line_that_starts_with_a_sign_is_found():
    listed = file("a.yml", "@@ -1 +1,2 @@\n on:\n+- push to main\n---- old mark\n")
    looks = [row("a.yml", "- push to main"), row("a.yml", "+- push to main")]
    b = brief(pull(listed), Writer(look_at=[*looks, row("a.yml", "--- old mark")]))
    assert [look.line for look in b.look_at] == ["- push to main"] * 2 + ["--- old mark"]


def test_there_is_room_for_long_quotes():
    long = "x " * 200
    b = brief(pull(file(patch=f"+{long}")), Writer(look_at=[row(line=long)] * 3))
    assert [len(look.line) for look in b.look_at] == [prep.LINE] * 3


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
