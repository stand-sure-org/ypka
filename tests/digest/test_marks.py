"""The owner's marks, and what they do to the pages that follow (S4)."""

import json
import sqlite3
import stat

import pytest

from tests.digest.fakes import ev, keep_all, note
from tests.digest.test_carry import DAY1, URL, page, pending, says, second
from tests.digest.test_run import FakeGitHub, add, make
from ypka.digest import saved
from ypka.digest.facts import Facts
from ypka.digest.items import Ref
from ypka.digest.marks import FOLLOW, OK, WRONG, Marks, latest

PAGE1, PAGE2 = "2026-01-01-060509", "2026-01-02-060509"


@pytest.fixture
def marks(tmp_path):
    m = Marks(tmp_path)
    yield m
    m.close()


def row(result, text):
    return next(i for i in page(result)["items"] if i["text"] == text)


def mark(marks, result, text, verdict):
    i = row(result, text)
    marks.set(result.path.stem, i["id"], i["key"], verdict, 1)


def first(store, tmp_path, *notes, **more):
    add(store, ev(1, text="alpha PR #5 is on the screen"))
    return make(store, tmp_path, now=DAY1, notes=says(*notes), **more)


def texts(result):
    return [i["text"] for i in page(result)["items"]]


# the file --------------------------------------------------------------------------------------


def test_marks_are_owner_only_and_hold_ids_times_and_verdicts(marks, tmp_path):
    marks.set(PAGE2, "d1", f"{PAGE1}/d3", OK, 77)
    assert stat.S_IMODE((tmp_path / "marks.db").stat().st_mode) == 0o600
    db = sqlite3.connect(tmp_path / "marks.db")
    columns = [c[1] for c in db.execute("PRAGMA table_info(mark)")]
    [found] = db.execute("SELECT * FROM mark")
    db.close()
    assert columns == ["page", "item", "key", "verdict", "marked_ms", "shown_ms"]
    assert found == (PAGE2, "d1", f"{PAGE1}/d3", OK, 77, saved.made_ms(PAGE1))


def test_a_second_mark_replaces_the_first_and_can_be_taken_back(marks):
    marks.set(PAGE1, "d3", f"{PAGE1}/d3", FOLLOW, 1)
    marks.set(PAGE2, "d1", f"{PAGE1}/d3", WRONG, 2)
    marks.set(PAGE2, "d1", f"{PAGE1}/d3", OK, 3)
    assert marks.on(PAGE2) == {"d1": OK}
    assert marks.latest() == {f"{PAGE1}/d3": OK}
    marks.clear(PAGE2, "d1")
    assert marks.latest() == {f"{PAGE1}/d3": FOLLOW}


def test_only_known_verdicts_are_kept(marks):
    with pytest.raises(ValueError, match="verdict"):
        marks.set(PAGE1, "d1", f"{PAGE1}/d1", "maybe", 1)


def test_missed_things_are_counted_per_page_without_words(marks):
    for change in (1, 1, -1):
        marks.missed(PAGE1, change)
    marks.missed(PAGE2, -1)
    assert (marks.missing(PAGE1), marks.missing(PAGE2)) == (1, 0)


def test_the_score_counts_marks(marks):
    for item, verdict in (("d1", OK), ("d2", WRONG), ("d3", FOLLOW)):
        marks.set(PAGE1, item, f"{PAGE1}/{item}", verdict, 1)
    marks.missed(PAGE1, 1)
    s = marks.score()
    assert (s.marked, s.wrong, s.pages, s.missed) == (3, 1, 1, 1)


def test_reading_marks_makes_no_file(tmp_path):
    assert latest(tmp_path) == {}
    assert not (tmp_path / "marks.db").exists()


# what they do to the next pages ----------------------------------------------------------------


@pytest.mark.parametrize("kind", ["done", "decided", "open"])
def test_a_follow_up_returns_as_open_until_it_is_ok(kind, store, tmp_path, marks):
    mark(marks, first(store, tmp_path, note("Install the gate", kind)), "Install the gate", FOLLOW)
    for days in (1, 2, 9, 20):
        result = second(store, tmp_path, days, 1500 * days)
        found = row(result, "Install the gate")
        assert (found["kind"], found["follow_up"]) == ("open", True)
        assert "You asked to follow this up" in result.path.read_text()
    mark(marks, result, "Install the gate", OK)
    assert "Install the gate" not in texts(second(store, tmp_path, 21, 40000))


def test_a_follow_up_on_waiting_work_still_waits(store, tmp_path, marks):
    asks = note("Merge PR #5", "waiting on you")
    mark(marks, first(store, tmp_path, asks), "Merge PR #5", FOLLOW)
    assert row(second(store, tmp_path), "Merge PR #5")["kind"] == "waiting on you"


def test_neither_github_nor_a_model_ends_a_follow_up(store, tmp_path, marks):
    def hub(state):
        return FakeGitHub(Facts(known={("acme/alpha", 5): Ref("acme/alpha", "T", URL, state, 5)}))

    asks = note("Merge PR #5", "waiting on you")
    mark(marks, first(store, tmp_path, asks, github=hub("open")), "Merge PR #5", FOLLOW)
    for days in (1, 2):
        result = second(
            store,
            tmp_path,
            days,
            1500 * days,
            github=hub("merged"),
            notes=says(note("PR #5 gone in", "done")),
            settled={"settled_by": 1},
            over={"over": "yes"},
        )
        found = row(result, "Merge PR #5")
        assert (found["kind"], found["probably_settled"]) == ("open", False)
        assert found["refs"][0]["state"] == "merged"


def test_a_follow_up_is_not_joined_to_another_item(store, tmp_path, marks):
    mark(marks, first(store, tmp_path, note("Fix the gate", "open")), "Fix the gate", FOLLOW)
    today = says(note("Repair the gate", "open"))
    result = second(store, tmp_path, notes=today, same={"same_as": 1})
    assert sorted(texts(result)) == ["Fix the gate", "Repair the gate"]


def test_a_follow_up_on_an_item_from_github_returns(store, tmp_path, marks):
    waits = Facts(awaiting=[Ref("acme/alpha", "A title", URL, "open", 5)])
    mark(marks, first(store, tmp_path, note("A"), github=FakeGitHub(waits)), "Review #5", FOLLOW)
    assert texts(second(store, tmp_path, github=FakeGitHub(waits))).count("Review #5") == 1
    merged = {("acme/alpha", 5): Ref("acme/alpha", "A title", URL, "merged", 5)}
    github = FakeGitHub(Facts(known=merged))
    found = row(second(store, tmp_path, 2, 3000, github=github), "Review #5")
    assert (found["kind"], found["refs"][0]["state"]) == ("open", "merged")
    assert github.wanted == [("acme/alpha", 5)]


@pytest.mark.parametrize("verdict", [OK, WRONG])
def test_pending_work_leaves_once_marked(verdict, store, tmp_path, marks):
    mark(marks, first(store, tmp_path, note("Fix the gate", "open")), "Fix the gate", verdict)
    assert pending(second(store, tmp_path)) == []


def test_a_mark_on_an_older_page_counts_too(store, tmp_path, marks):
    old = first(store, tmp_path, note("Fix the gate", "open"), note("Install it", "done"))
    second(store, tmp_path)
    mark(marks, old, "Fix the gate", OK)
    mark(marks, old, "Install it", FOLLOW)
    result = second(store, tmp_path, 2, 3000)
    assert [i["text"] for i in pending(result)] == ["Install it"]


def test_the_latest_mark_decides_whatever_page_it_is_on(store, tmp_path, marks):
    old = first(store, tmp_path, note("Install it", "done"))
    mark(marks, old, "Install it", FOLLOW)
    mark(marks, second(store, tmp_path), "Install it", OK)
    assert pending(second(store, tmp_path, 2, 3000)) == []
    mark(marks, old, "Install it", FOLLOW)
    assert [i["text"] for i in pending(second(store, tmp_path, 3, 4500))] == ["Install it"]


def test_a_mark_made_while_a_page_is_written_counts_for_the_next(store, tmp_path, marks):
    old = first(store, tmp_path, note("Fix the gate", "open"))

    def slow(user):
        mark(marks, old, "Fix the gate", OK)
        return keep_all(user)

    # The merge comes after the marks were read, and asks only when there are two notes.
    two = says(note("Other work"), note("More work"))
    assert len(pending(second(store, tmp_path, notes=two, merge=slow))) == 1
    assert pending(second(store, tmp_path, 2, 3000)) == []


def test_an_item_joined_to_a_newer_one_keeps_its_first_key(store, tmp_path, marks):
    old = first(store, tmp_path, note("Fix the gate", "open"))
    today = says(note("Repair the gate", "open"))
    result = second(store, tmp_path, notes=today, same={"same_as": 1})
    assert row(result, "Repair the gate")["key"] == row(old, "Fix the gate")["key"]


def test_marks_that_cannot_be_read_lose_no_follow_up(store, tmp_path, marks):
    mark(marks, first(store, tmp_path, note("Install it", "done")), "Install it", FOLLOW)
    second(store, tmp_path)
    marks.close()
    (tmp_path / "marks.db").write_bytes(b"not a database" * 100)
    result = second(store, tmp_path, 2, 3000)
    assert [i["text"] for i in pending(result)] == ["Install it"]
    assert any("marks could not be read" in p for p in page(result)["problems"])


def test_a_page_from_before_the_marks_still_works(store, tmp_path, marks):
    old = first(store, tmp_path, note("Install it", "done"), note("Fix the gate", "open"))
    path = old.path.with_suffix(".json")
    doc = json.loads(path.read_text())
    for i in doc["items"]:
        del i["key"], i["follow_up"]
    path.write_text(json.dumps(doc))
    done = next(i["id"] for i in doc["items"] if i["text"] == "Install it")
    marks.set(old.path.stem, done, f"{old.path.stem}/{done}", FOLLOW, 1)
    left = sorted(i["text"] for i in pending(second(store, tmp_path)))
    assert left == ["Fix the gate", "Install it"]


def test_a_mark_on_one_of_two_joined_items_does_not_end_the_other(store, tmp_path, marks):
    old = first(store, tmp_path, note("Fix auth", "open"), note("Fix login", "open"))
    today = says(note("Fix auth and login", "open"))
    second(store, tmp_path, notes=today, same={"same_as": 1})
    mark(marks, old, "Fix auth", OK)
    third = second(store, tmp_path, 2, 3000)
    assert [i["text"] for i in pending(third)] == ["Fix auth and login"]
    mark(marks, third, "Fix auth and login", OK)
    assert pending(second(store, tmp_path, 3, 4500)) == []


@pytest.mark.parametrize("how", ["gone", "broken"])
def test_a_follow_up_whose_page_is_lost_is_said_once(how, store, tmp_path, marks):
    old = first(store, tmp_path, note("Install it", "done"))
    second(store, tmp_path)
    mark(marks, old, "Install it", FOLLOW)
    path = old.path.with_suffix(".json")
    if how == "gone":
        path.unlink()
    else:
        path.write_text("{")
    said = [
        sum(
            "asked to follow up" in p
            for p in page(second(store, tmp_path, d, 1500 * d))["problems"]
        )
        for d in (2, 3)
    ]
    assert said == [1, 0]


def test_a_stray_file_is_not_a_page(store, tmp_path, marks):
    first(store, tmp_path, note("Fix the gate", "open"))
    (tmp_path / "pages/zzz.json").write_text('{"items": [], "gone_quiet": []}')
    assert [i["text"] for i in pending(second(store, tmp_path))] == ["Fix the gate"]
