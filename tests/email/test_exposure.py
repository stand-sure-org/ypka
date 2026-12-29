"""Every message and address here is invented."""

import dataclasses
import typing

import pytest

from ypka.email.exposure import (
    LONGEST_LOOK_S,
    Exposure,
    Match,
    Message,
    Opening,
    Sighting,
    exposures,
    match,
    score,
)

ME = "me@example.com"
GMAIL = "https://mail.google.com/mail/u/0/"


def gmail(at, subject, tail="Gmail - Google Chrome"):
    return Sighting(f"s{at}", at, "Google Chrome", GMAIL, f"{subject} - {ME} - {tail}")


def other(at):
    return Sighting(f"s{at}", at, "Ghostty", None, "~/work")


def mail(key, subject, arrived=0, thread=None):
    return Message(key, thread or key, subject, arrived)


LUNCH = mail("m1", "Lunch on Friday")
PLAN = mail("m2", "The plan - part 2")


def keys(sightings, messages):
    return [m.message for m in match(sightings, messages).matches]


# --- which message a title names ---


@pytest.mark.parametrize(
    "tail", ["Gmail", "Gmail - Google Chrome", "Example Mail - Google Chrome - Work"]
)
def test_a_gmail_title_names_its_message(tail):
    assert keys([gmail(10, "Lunch on Friday", tail)], [LUNCH, PLAN]) == ["m1"]


def test_a_subject_may_hold_the_separator():
    assert keys([gmail(10, "The plan - part 2")], [LUNCH, PLAN]) == ["m2"]


@pytest.mark.parametrize("shown", ["Re: Lunch on Friday", "RE: Fwd:  lunch on  friday"])
def test_reply_marks_capitals_and_spaces_do_not_matter(shown):
    assert keys([gmail(10, shown)], [LUNCH]) == ["m1"]


@pytest.mark.parametrize(
    ("app", "url", "title", "client"),
    [
        ("Google Chrome", GMAIL, f"Lunch on Friday - {ME} - Gmail", "gmail web"),
        (
            "Google Chrome",
            "https://mail.proton.me/u/0/inbox",
            f"Lunch on Friday | {ME} | Proton Mail",
            "proton web",
        ),
        ("Proton Mail", None, f"Lunch on Friday | {ME} | Proton Mail", "proton app"),
        ("Mail", None, "Lunch on Friday", "mail app"),
    ],
)
def test_each_client_is_told_apart(app, url, title, client):
    got = match([Sighting("s", 10, app, url, title)], [LUNCH]).matches
    assert got == (Match("m1", client, 10),)


@pytest.mark.parametrize(
    "url", ["https://example.com/mail.google.com", "https://mail.google.com.example.com/", None]
)
def test_a_page_elsewhere_is_not_mail(url):
    seen = Sighting("s", 10, "Google Chrome", url, f"Lunch on Friday - {ME} - Gmail")
    assert match([seen], [LUNCH]).matches == ()


@pytest.mark.parametrize("folder", ["Inbox", "Inbox (3)", "Inbox (1,204)", "Search results"])
def test_a_list_of_messages_is_not_a_message(folder):
    got = match([gmail(10, folder)], [mail("m9", folder)])
    assert (got.matches, got.unmatched) == ((), 0)


def test_a_message_cannot_be_seen_before_it_arrives():
    got = match([gmail(10, "Lunch on Friday")], [mail("m1", "Lunch on Friday", arrived=11)])
    assert (got.matches, got.unmatched) == ((), 1)


def test_in_one_thread_the_newest_message_that_had_arrived_is_meant():
    thread = [mail(f"m{t}", "Re: Lunch", arrived=t, thread="t") for t in (1, 5, 20)]
    assert keys([gmail(10, "Lunch")], thread) == ["m5"]


def test_the_same_subject_in_two_threads_is_counted_and_not_guessed():
    got = match([gmail(10, "Daily report")], [mail("a", "Daily report"), mail("b", "Daily report")])
    assert (got.matches, got.ambiguous, got.unmatched) == ((), 1, 0)


@pytest.mark.parametrize("subject", ["", "  ", "Re:"])
def test_a_message_without_a_subject_is_never_matched(subject):
    seen = Sighting("s", 10, "Mail", None, subject)
    assert match([seen], [mail("m", subject)]).matches == ()


# --- how long: an estimate ---


def test_the_look_lasts_until_the_next_event_of_any_app():
    seen = [other(35), gmail(10, "Lunch on Friday"), gmail(20, "Lunch on Friday")]
    assert exposures(seen, [LUNCH]) == [Exposure("m1", "gmail web", 10, 20, 2, 25)]


def test_a_long_silence_counts_only_up_to_the_cap():
    seen = [gmail(10, "Lunch on Friday"), other(9_999)]
    assert exposures(seen, [LUNCH])[0].estimated_s == LONGEST_LOOK_S


def test_with_no_later_event_the_time_is_not_known():
    assert exposures([gmail(10, "Lunch on Friday")], [LUNCH])[0].estimated_s is None


def test_a_message_not_seen_has_no_row_rather_than_a_zero():
    assert exposures([other(1)], [LUNCH]) == []


def test_two_clients_are_two_rows():
    seen = [gmail(10, "Lunch on Friday"), Sighting("x", 12, "Mail", None, "Lunch on Friday")]
    assert [e.client for e in exposures(seen, [LUNCH])] == ["gmail web", "mail app"]


# --- FR-021 ---


def test_what_comes_out_has_no_place_for_a_title_or_text():
    hints = typing.get_type_hints(Exposure)
    texts = [n for n, t in hints.items() if t not in (int, float, float | None)]
    assert texts == ["message", "client"]  # an opaque key, and one of four fixed names
    assert typing.get_args(hints["client"].__value__)
    assert set(typing.get_type_hints(Match)) == {"message", "client", "at"}


def test_what_goes_in_does_not_show_its_text():
    shown = repr([gmail(1, "Lunch on Friday"), LUNCH, match([gmail(1, "Lunch")], [LUNCH])])
    assert "unch" not in shown
    assert "example.com" not in shown


def test_a_message_is_frozen():
    with pytest.raises(dataclasses.FrozenInstanceError):
        LUNCH.subject = "x"


# --- NFR-009 ---


def session(right, wrong, opened=20):
    """Messages opened a minute apart; some are matched, some to a message not opened."""
    openings = [Opening(f"k{i}", i * 60) for i in range(opened)]
    found = [Match(f"k{i}", "gmail web", i * 60 + 2) for i in range(right)]
    found += [Match("z", "gmail web", i * 60 + 2) for i in range(right, right + wrong)]
    return score(found, openings, "gmail web")


@pytest.mark.parametrize(
    ("right", "wrong", "opened", "passes"),
    [
        (16, 1, 20, True),
        (20, 0, 20, True),
        (15, 0, 20, False),
        (16, 2, 20, False),
        (16, 0, 16, False),
    ],
)
def test_the_bar(right, wrong, opened, passes):
    got = session(right, wrong, opened)
    assert (got.right, got.wrong, got.missed) == (right, wrong, opened - right - wrong)
    assert got.passes is passes


def test_an_opening_matched_right_and_wrong_is_wrong():
    found = [Match("a", "gmail web", 1), Match("b", "gmail web", 30)]
    got = score(found, [Opening("a", 0)], "gmail web")
    assert (got.right, got.wrong) == (0, 1)


def test_one_opened_message_taken_for_another_is_wrong():
    found = [Match("b", "gmail web", 30), Match("b", "gmail web", 70)]
    got = score(found, [Opening("a", 0), Opening("b", 60)], "gmail web")
    assert (got.right, got.wrong) == (1, 1)


def test_a_late_sight_of_the_message_before_is_not_a_mistake():
    found = [Match("a", "gmail web", 61), Match("b", "gmail web", 63)]
    got = score(found, [Opening("a", 0), Opening("b", 60)], "gmail web")
    assert (got.right, got.wrong, got.missed) == (1, 0, 1)


def test_another_client_and_what_came_before_are_left_out():
    found = [Match("z", "mail app", 5), Match("z", "gmail web", -5), Match("a", "gmail web", 5)]
    assert score(found, [Opening("a", 0)], "gmail web").right == 1
