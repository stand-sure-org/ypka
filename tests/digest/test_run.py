import json
import os
import stat
from datetime import UTC, datetime

import pytest

from tests.digest.fakes import FakeModel, ev, ids, note
from ypka.digest import run
from ypka.digest.facts import Facts
from ypka.digest.items import Ref
from ypka.digest.model import ModelDown

NOW = datetime(2026, 1, 2, 6, 5, 9, tzinfo=UTC)


def add(store, *events):
    for e in events:
        payload = {"window": {"title": e.title, "url": e.url}, "content": {"text": e.text}}
        store.save({"id": e.id, "ts_ms": e.ts_ms, "app": e.app}, payload)


def make(store, tmp_path, now=NOW, checker=None, problems=(), github=None, **replies):
    return run.make(
        store,
        tmp_path,
        ["alpha"],
        FakeModel(**replies),
        checker or FakeModel(),
        now=now,
        tz=UTC,
        problems=problems,
        github=github,
    )


def pages(tmp_path):
    return sorted((tmp_path / "pages").glob("*")) if (tmp_path / "pages").exists() else []


def test_a_page_is_written_and_its_events_deleted(store, tmp_path):
    add(store, ev(1, text="the parser was merged"), ev(2, "ypka digest 2026-01-01 06:00"))
    result = make(store, tmp_path)
    assert result.path.name == "2026-01-02-060509.html"
    assert "Merged the parser" in result.path.read_text()
    assert store.events() == []  # the old page's window too
    assert {stat.S_IMODE(p.stat().st_mode) for p in pages(tmp_path)} == {0o600}
    assert stat.S_IMODE((tmp_path / "pages").stat().st_mode) == 0o700


def test_the_items_are_kept_without_captured_lines(store, tmp_path):
    add(store, ev(1, "private window", "private line of text"))
    doc = json.loads(make(store, tmp_path).path.with_suffix(".json").read_text())
    assert doc["items"][0]["text"] == "Merged the parser"
    assert doc["items"][0]["id"] == "d1"
    assert "private" not in json.dumps(doc)


def test_nothing_saved_makes_no_page(store, tmp_path):
    assert make(store, tmp_path) is None
    assert pages(tmp_path) == []


def test_a_model_that_is_down_loses_nothing(store, tmp_path):
    add(store, ev(1))
    with pytest.raises(ModelDown):
        make(store, tmp_path, notes=ModelDown("gone"))
    with pytest.raises(ModelDown):
        make(store, tmp_path, checker=FakeModel(check=ModelDown("gone")))
    assert len(store.events()) == 1
    assert pages(tmp_path) == []


def test_if_no_hour_could_be_read_there_is_no_page(store, tmp_path):
    add(store, ev(1), ev(61))
    with pytest.raises(run.NothingRead):
        make(store, tmp_path, notes="{")
    assert len(store.events()) == 2
    assert pages(tmp_path) == []


def test_a_window_that_could_not_be_read_is_named_and_waits_for_the_next_page(store, tmp_path):
    add(store, ev(1, "a"), ev(2, "b"), ev(3, "a"))
    half = lambda user: "{" if 1 in ids(user) else {"items": [note(sources=[2])]}  # noqa: E731
    result = make(store, tmp_path, notes=half)
    assert [e.id for e in store.events()] == ["000001", "000003"]
    assert "could not be read" in result.path.read_text()
    assert result.held == 2


@pytest.mark.parametrize("broken", ["replace", "fsync"])
def test_a_page_that_cannot_be_written_deletes_nothing(store, tmp_path, monkeypatch, broken):
    add(store, ev(1))

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(run.os, broken, fail)
    with pytest.raises(OSError, match="disk full"):
        make(store, tmp_path)
    assert len(store.events()) == 1
    assert pages(tmp_path) == []


def test_events_that_arrive_during_the_run_stay(store, tmp_path):
    add(store, ev(1))

    def reply(user):
        add(store, ev(2))
        return {"items": []}

    make(store, tmp_path, notes=reply)
    assert [e.id for e in store.events()] == ["000002"]


def test_two_pages_in_one_day_are_two_files(store, tmp_path):
    add(store, ev(1))
    make(store, tmp_path)
    add(store, ev(200))
    second = make(store, tmp_path, now=NOW.replace(hour=9))
    assert len(pages(tmp_path)) == 4
    # the second starts where the first ended, and names what lies between
    assert "00:01" in second.path.read_text()


def test_problems_from_collecting_are_on_the_page(store, tmp_path):
    add(store, ev(1))
    result = make(store, tmp_path, problems=["3 memos could not be saved"])
    assert "3 memos could not be saved" in result.path.read_text()
    doc = json.loads(result.path.with_suffix(".json").read_text())
    assert doc["problems"] == ["3 memos could not be saved"]  # an agent must see them too


def test_pages_go_after_thirty_days(store, tmp_path):
    add(store, ev(1))
    first = make(store, tmp_path).path
    old = NOW.timestamp() - 31 * 86400
    other = first.with_name("mine.txt")
    other.write_text("not a page")
    for p in (first, first.with_suffix(".json"), other):
        os.utime(p, (old, old))
    add(store, ev(2))
    make(store, tmp_path, now=NOW.replace(hour=9))
    assert not first.exists()
    assert not first.with_suffix(".json").exists()
    assert other.exists()
    assert len(pages(tmp_path)) == 3


class FakeGitHub:
    repositories = ("acme/alpha",)

    def __init__(self, facts, pulls=None):
        self.reply = facts
        self.wanted = None
        self.read = pulls or {}
        self.waiting = None

    def facts(self, wanted):
        self.wanted = list(wanted)
        return self.reply

    def pulls(self, wanted):
        self.waiting = list(wanted)
        return self.read, ["1 has no brief"] if len(self.read) < len(self.waiting) else []


def test_github_has_the_last_word(store, tmp_path):
    add(store, ev(1, text="alpha PR #5 is ready, please merge"))
    url = "https://github.com/acme/alpha/pull/"
    facts = Facts(
        known={("acme/alpha", 5): Ref("acme/alpha", "Parse it", f"{url}5", "merged", 5)},
        awaiting=[Ref("acme/alpha", "Print it", f"{url}9", "open", 9)],
        problems=["GitHub was slow"],
    )
    github = FakeGitHub(facts)
    asks = {"items": [note("Merge PR #5", "waiting on you")]}
    result = make(store, tmp_path, github=github, notes=asks)
    assert github.wanted == [("acme/alpha", 5)]
    rows = json.loads(result.path.with_suffix(".json").read_text())["items"]
    assert [(r["kind"], r["refs"][0]["state"], r["from_github"]) for r in rows] == [
        ("waiting on you", "open", True),
        ("done", "merged", False),
    ]
    html = result.path.read_text()
    assert "GitHub was slow" in html
    assert "alpha #5</a>, merged" in html
    assert "not checked" not in html
    assert "could not be checked" not in html


@pytest.fixture
def nine():
    """Pull request 9 waits by GitHub's account, and can be read."""
    url = "https://github.com/acme/alpha/pull/9"
    facts = Facts(awaiting=[Ref("acme/alpha", "Print it", url, "open", 9)])
    file = {"path": "a.py", "status": "modified", "patch": "+private code", "shown": True}
    pull = {"repo": "acme/alpha", "number": 9, "title": "Print it", "body": "", "head": "c0ffee"}
    pull |= {"state": "open", "files": [file], "checks": "failed", "failed": ["CI"]}
    pull |= {"review": "none", "remarks": [], "missing": {}}
    return FakeGitHub(facts, {("acme/alpha", 9): pull})


def test_a_waiting_pull_request_has_a_brief(store, tmp_path, nine):
    add(store, ev(1))
    checker = FakeModel(brief={"changes": "It prints."})
    path = make(store, tmp_path, github=nine, checker=checker).path
    assert nine.waiting == [("acme/alpha", 9)]
    doc = path.with_suffix(".json").read_text()
    [ref] = json.loads(doc)["items"][0]["refs"]
    assert (ref["brief"]["changes"], ref["brief"]["failed"]) == ("It prints.", ["CI"])
    assert "It prints." in path.read_text()
    assert "private code" not in doc + path.read_text()


def test_one_that_could_not_be_read_is_a_problem(store, tmp_path, nine):
    nine.read = {}
    add(store, ev(1))
    assert "1 has no brief" in make(store, tmp_path, github=nine).path.read_text()


def test_a_model_that_goes_down_at_the_briefs_does_not_cost_the_page(store, tmp_path, nine):
    add(store, ev(1))
    checker = FakeModel(brief=ModelDown("gone"))
    html = make(store, tmp_path, github=nine, checker=checker).path.read_text()
    assert "failed: CI" in html
    assert store.events() == []
