from datetime import UTC

import pytest

from tests.digest.fakes import FakeModel, ev
from ypka.digest import items
from ypka.digest.group import group
from ypka.digest.items import Ref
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


# GitHub ----------------------------------------------------------------------------------------

BETA = "acme/beta"


def asked(text, *events, repositories=(BETA,), project="alpha"):
    groups = group(list(events), UTC)
    [item] = items.merge([n(1, text, project=project)], FakeModel()).items
    return items.wanted([item], groups, repositories)


@pytest.mark.parametrize(
    "line", ["beta PR #61 is merged", "acme/beta#61 is merged", f"see {URL61}"]
)
def test_github_is_asked_about_a_number_its_source_ties_to_a_listed_repository(line):
    assert asked("Merged #61", ev(1, "terminal", line)) == [(BETA, 61)]


@pytest.mark.parametrize(
    "line",
    [
        "https://github.com/private-words/beta/pull/61",
        "private-words/beta#61 is merged",
        "https://github.com/acme/private-words/pull/61",
        "merged #61 just now",
        "beta#6 and beta#610",
    ],
)
def test_nothing_else_on_the_screen_is_asked_about(line):
    assert asked("Merged #61", ev(1, "terminal", line), project="beta") == []


def test_a_number_github_never_gives_is_not_asked_about():
    big = 2**31
    assert asked(f"Merged #0 and #{big}", ev(1, "terminal", f"beta#0 is in, beta#{big} too")) == []


def test_github_s_title_and_state_replace_the_window_s():
    groups = group([ev(1, PR61, url=URL61)], UTC)
    [item] = items.merge([n(1, "Merged PR #61")], FakeModel()).items
    items.add_names([item], groups, ["beta"], {(BETA, 61): Ref(BETA, "Renamed", URL61, "merged")})
    assert item.refs[61] == Ref("beta", "Renamed", URL61, "merged")


def test_a_renamed_pull_request_is_known_by_its_old_title():
    lines = "Fix the padding of the table is in"
    groups = group([ev(1, "terminal", lines), ev(2, PR61, url=URL61)], UTC)
    [item] = items.merge([n(1, "Merge #61: Fix the padding of the table")], FakeModel()).items
    assert items.wanted([item], groups, [BETA]) == [(BETA, 61)]
    items.add_names([item], groups, ["beta"], {(BETA, 61): Ref(BETA, "Renamed", URL61, "merged")})
    assert (item.refs[61].title, item.text) == ("Renamed", "Merge #61")


def test_the_same_name_under_another_owner_is_another_repository():
    title = "Something else altogether · Pull Request #61 · other/beta"
    groups = group([ev(1, title, url="https://github.com/other/beta/pull/61")], UTC)
    [item] = items.merge([n(1, "Merged PR #61")], FakeModel()).items
    items.add_names([item], groups, ["beta"], {(BETA, 61): Ref(BETA, "Wrong one", URL61, "merged")})
    assert item.refs[61].title == "Something else altogether"


def pending(text, *states, kind="waiting on you"):
    refs = {61 + k: Ref("beta", "T", "u", s) for k, s in enumerate(states)}
    item = items.Item("beta", kind, text, "h", [1], refs=refs)
    items.settle([item])
    return item.kind


@pytest.mark.parametrize(
    "text",
    [
        "Merge #61",
        "Review and merge PR #61.",
        "Approve the pull request #61",
        "PR #61 is waiting for your review",
        "PR #61 needs approval",
        "#61 is ready to merge",
        "PR #61 awaiting review",
        "PR #61 needs your final approval",
        "PR #61 needs to be reviewed",
        "PR #61 needs to be merged",
    ],
)
@pytest.mark.parametrize("kind", ["waiting on you", "open"])
def test_a_merged_pull_request_does_not_wait_for_its_merge(text, kind):
    assert pending(text, "merged", kind=kind) == "done"
    assert pending(text, "closed", kind=kind) == "done"
    for state in ("open", "draft", ""):
        assert pending(text, state, kind=kind) == kind


def test_the_rest_of_an_item_is_not_lost_with_its_merge():
    assert pending("Merge #61 and restart the gate", "merged") == "open"


@pytest.mark.parametrize(
    "text",
    [
        "Restart the gate after PR #61",
        "Approve the install of #61",
        "Answer issue #61",
        "PR #61 needs a rebase before the merge",
        "PR #61 needs deploy approval",
        "PR #61 is waiting for install approval",
    ],
)
def test_work_that_only_names_a_merged_pull_request_still_waits(text):
    assert pending(text, "merged") == "waiting on you"


def test_every_pull_request_must_be_finished():
    assert pending("Merge #61 and #62", "merged", "open") == "waiting on you"
    assert pending("Merge #61 and #62", "merged") == "waiting on you"  # #62 is not named
    assert pending("Merge #61 and #62", "merged", "merged") == "done"


def test_what_awaits_review_is_added_once():
    named = items.Item("beta", "waiting on you", "Merge #61", "h", [1])
    named.refs[61] = Ref("beta", "T", URL61, "open")
    rows = [named]
    url = "https://github.com/acme/elsewhere/pull/7"
    waits = [Ref(BETA, "T", URL61, "open", 61), Ref("acme/elsewhere", "U", url, "open", 7)]
    items.add_awaiting(rows, waits, ["beta"])
    assert [(i.project, i.text, i.from_github) for i in rows[1:]] == [("other", "Review #7", True)]
    assert rows[1].refs[7].repo == "elsewhere"
