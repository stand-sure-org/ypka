from datetime import UTC

import pytest

from tests.digest.fakes import FakeModel, ev
from ypka.digest import items
from ypka.digest.group import group
from ypka.digest.model import ModelDown
from ypka.digest.notes import Note


def n(num, text="x", kind="done", project="alpha", hour="1970-01-01 10", sources=None):
    return Note(num, hour, project, kind, text, sources or [num])


def test_notes_about_one_thing_become_one_item_in_its_last_state():
    model = FakeModel(merge={"items": [{"kind": "done", "text": "Fixed it", "from": [1, 2, 77]}]})
    late = "1970-01-02 00"
    result = items.merge([n(1, kind="open", hour="1970-01-01 23"), n(2, hour=late)], model)
    [item] = result.items
    assert (item.kind, item.text, item.hour, item.sources) == ("done", "Fixed it", late, [1, 2])
    assert (result.failed, result.minor) == ([], 0)


def test_a_single_note_needs_no_model():
    model = FakeModel()
    assert [i.text for i in items.merge([n(1, "a"), n(2, "b", project="beta")], model).items] == [
        "a",
        "b",
    ]
    assert model.asked == []


def test_a_state_no_note_had_is_not_believed():
    model = FakeModel(merge={"items": [{"kind": "done", "text": "t", "from": [1, 2]}]})
    assert items.merge([n(1, kind="open"), n(2, kind="open")], model).items[0].kind == "open"


def test_open_work_the_merge_forgot_is_put_back_and_the_rest_counted():
    model = FakeModel(merge={"items": [{"kind": "done", "text": "t", "from": [1]}]})
    result = items.merge([n(1), n(2, "answer me", "waiting on you"), n(3, "small")], model)
    assert [i.text for i in result.items] == ["t", "answer me"]
    assert result.minor == 1


def test_work_opened_after_the_thing_that_finished_is_not_merged_away():
    model = FakeModel(merge={"items": [{"kind": "done", "text": "t", "from": [1, 2]}]})
    result = items.merge([n(1, "done first"), n(2, "opened later", "open")], model)
    assert [(i.kind, i.text, i.notes) for i in result.items] == [
        ("done", "t", [1]),
        ("open", "opened later", [2]),
    ]
    settled_later = items.merge([n(1, kind="open"), n(2)], model)
    assert [(i.kind, i.notes) for i in settled_later.items] == [("done", [1, 2])]


def test_a_failed_merge_keeps_every_note():
    result = items.merge([n(1, "a"), n(2, "b")], FakeModel(merge="{"))
    assert [i.text for i in result.items] == ["a", "b"]
    assert result.failed == ["alpha"]


def settled(model, *notes):
    # the first note alone is the item; the others are only notes
    [item] = items.merge([notes[0]], model).items
    failed = items.find_settled([item], list(notes), model)
    return item, failed


def test_an_item_that_may_be_settled_stays_and_says_so():
    first = n(1, kind="open", hour="1970-01-01 23")
    later = n(2, "Fixed", project="beta", hour="1970-01-02 00")
    item, failed = settled(FakeModel(settled={"settled_by": 2}), first, later)
    assert item.kind == "open"
    assert item.settled_by is later
    assert failed == 0


def test_a_note_from_before_midnight_cannot_settle_one_from_after():
    model = FakeModel(settled={"settled_by": 2})
    item, _ = settled(model, n(1, kind="open", hour="1970-01-02 00"), n(2, hour="1970-01-01 23"))
    assert item.settled_by is None
    assert model.asked == []


def test_a_settling_note_that_was_not_offered_is_ignored():
    item, _ = settled(FakeModel(settled={"settled_by": 9}), n(1, kind="open"), n(2))
    assert item.settled_by is None


def test_an_unreadable_settling_reply_is_counted():
    item, failed = settled(FakeModel(settled="{"), n(1, kind="open"), n(2))
    assert (item.settled_by, failed) == (None, 1)


@pytest.mark.parametrize(
    ("reply", "verdict"),
    [({"verdict": "supported"}, "supported"), ({"verdict": "partly"}, "partly"), ("{", None)],
)
def test_the_checker_sees_the_sources_and_may_fail(reply, verdict):
    groups = group([ev(1, "a", "the evidence is here"), ev(2, "b", "something unrelated")], UTC)
    [item] = items.merge([n(1)], FakeModel()).items
    model = FakeModel(check=reply)
    items.check([item], groups, model)
    assert item.verdict == verdict
    assert "the evidence is here" in model.asked[0][1]
    assert "something unrelated" not in model.asked[0][1]


def test_a_checker_that_is_down_stops_the_run():
    [item] = items.merge([n(1)], FakeModel()).items
    with pytest.raises(ModelDown):
        items.check([item], group([ev(1)], UTC), FakeModel(check=ModelDown("gone")))


# names -----------------------------------------------------------------------------------------

PR61 = "Fix the padding of the table by someone · Pull Request #61 · acme/beta"
URL61 = "https://github.com/acme/beta/pull/61"


def named(text, *events, project="alpha", sources=None):
    groups = group(list(events), UTC)
    [item] = items.merge([n(1, text, project=project, sources=sources or [1])], FakeModel()).items
    items.add_names([item], groups, ["alpha", "beta"])
    return item


def test_a_number_its_own_source_ties_to_a_repository_gets_a_name_and_link():
    item = named("Merged PR #61", ev(1, PR61, url=URL61))
    ref = item.refs[61]
    assert (ref.title, ref.repo, ref.url) == ("Fix the padding of the table", "beta", URL61)
    assert item.project == "beta"  # its only number belongs there


def test_a_number_tied_by_another_window_only_stays_bare():
    item = named("Merged #61", ev(1, "terminal", "merged #61 just now"), ev(2, PR61, url=URL61))
    assert item.refs == {}
    assert item.project == "alpha"


@pytest.mark.parametrize("line", ["beta PR #61 is merged", "beta#61 is merged now", f"see {URL61}"])
def test_a_source_that_names_the_repository_in_its_text(line):
    assert 61 in named("Merged #61", ev(1, "terminal", line), ev(2, PR61, url=URL61)).refs


def test_a_longer_number_is_not_this_one():
    url = "https://github.com/acme/beta/pull/6"
    title = "Another change entirely · Pull Request #6 · acme/beta"
    item = named("Merged #6", ev(1, "terminal", f"see {url}1"), ev(2, title, url=url))
    assert item.refs == {}


def test_a_name_with_a_number_does_not_join_the_next_line():
    url = "https://github.com/acme/beta/pull/6"
    title = "Another change entirely · Pull Request #6 · acme/beta"
    item = named("Merged #6", ev(1, title, "11 files changed", url=url))
    assert 6 in item.refs


def test_two_repositories_with_the_number_leave_it_bare():
    other = "Something else altogether · Pull Request #61 · acme/gamma"
    assert named("Merged #61", ev(1, PR61), ev(2, other), sources=[1, 2]).refs == {}


def test_the_name_is_not_said_twice():
    item = named("Merged #61: Fix the padding of the table", ev(1, PR61, url=URL61))
    assert item.text == "Merged #61"
