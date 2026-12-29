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
    received,
    score,
)
from ypka.email.index import Message as Stored

ME = "me@example.com"
GMAIL = "https://mail.google.com/mail/u/0/"


def gmail(at, subject, tail="Gmail - Google Chrome"):
    return Sighting(f"s{at}", at, "Google Chrome", GMAIL, f"{subject} - {ME} - {tail}")


def other(at):
    return Sighting(f"s{at}", at, "Ghostty", None, "~/work")


def mail(key, subject, arrived=0, thread=None, own=ME):
    return Message(key, thread or key, frozenset({own}), subject, arrived)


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


def test_re_inbox_is_a_message():
    assert keys([gmail(10, "Re: Inbox")], [mail("m9", "Re: Inbox")]) == ["m9"]


def test_an_account_that_is_not_read_does_not_lend_its_titles():
    seen = Sighting("s", 10, "Google Chrome", GMAIL, "Lunch on Friday - you@example.net - Gmail")
    got = match([seen], [LUNCH])
    assert (got.matches, got.unmatched, got.other_account) == ((), 0, 1)


def test_capitals_in_an_address_do_not_matter():
    assert keys(
        [gmail(10, "Lunch on Friday")], [mail("m1", "Lunch on Friday", own="Me@Example.com")]
    )


def test_the_account_tells_two_messages_with_one_subject_apart():
    both = [mail("a", "Daily report"), mail("b", "Daily report", own="you@example.net")]
    assert keys([gmail(10, "Daily report")], both) == ["a"]


@pytest.mark.parametrize("who", ["alice@example.com", ME])
def test_a_title_cut_short_names_nothing(who):
    seen = Sighting("s", 10, "Google Chrome", GMAIL, f"Lunch on Friday - {who} - and much mo")
    got = match([seen], [LUNCH])
    assert (got.matches, got.unread) == ((), 1)


def test_a_message_cannot_be_seen_before_it_arrives():
    got = match([gmail(10, "Lunch on Friday")], [mail("m1", "Lunch on Friday", arrived=11)])
    assert (got.matches, got.unmatched) == ((), 1)


def test_a_sight_is_cut_to_its_second_so_mail_of_that_second_counts():
    two = [mail("old", "Weekly sync", arrived=1), mail("new", "Weekly sync", arrived=10.4)]
    got = match([gmail(10, "Weekly sync")], two)
    assert (got.matches, got.ambiguous) == ((), 1)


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


# --- from Mail.app's index ---


def stored(number, sender="ann@example.org", account="A", sent=False, **more):
    fields = {"at": number, "subject": "Lunch", "thread": 1, "in_list": False} | more
    return Stored(
        message_id=number, account=account, sender=sender, sent=sent, unsubscribe=False,
        refs=frozenset(), inbox=True, answered=False, **fields,
    )  # fmt: skip


def sent(*senders, account="A"):
    return [stored(100 + n, s, account, sent=True) for n, s in enumerate(senders)]


def titled(address, at=60):
    return Sighting("s", at, "Google Chrome", GMAIL, f"Lunch - {address} - Gmail")


def test_an_account_answers_to_each_address_it_sends_from():
    """Gmail's title has the address of the login, and the owner may send mostly from another."""
    mine = received([stored(1), *sent("Me@Work.example", "me@work.example", ME)])
    assert mine[0].addresses == {"me@work.example", ME}
    assert keys([titled(ME)], mine) == keys([titled("me@work.example")], mine) == ["1"]


def test_an_account_that_sent_nothing_matches_nothing():
    got = match([gmail(10, "Lunch")], received([stored(1)]))
    assert (got.matches, got.other_account) == ((), 1)


def test_a_rare_sender_does_not_lend_its_account_another_ones_titles():
    mine = received([stored(1), *sent(*[ME] * 100, "me@work.example")])
    got = match([titled("me@work.example", at=300)], mine)
    assert (got.matches, got.other_account) == ((), 1)


def test_known_limit_a_mailbox_that_is_not_read_can_lend_its_titles():
    """If an account often sends as the login of a mailbox that is not read, that one's titles pass
    for its own, and a message with the same subject is matched wrongly (DESIGN 5)."""
    mine = received([stored(1), *sent(ME, ME, "me@unread.example")])
    assert keys([titled("me@unread.example")], mine) == ["1"]


def test_an_address_belongs_to_the_account_that_sends_most_of_its_mail_from_it():
    """Mail.app can keep copies of one account's sent mail in the other."""
    you = "you@example.net"
    a = [stored(1), *sent(ME, ME, you)]
    b = [stored(2, account="B"), *sent(you, you, account="B")]
    assert [m.addresses for m in received(a + b)] == [{ME}, {you}]


def test_an_address_that_two_accounts_claim_alike_is_neithers():
    main = [stored(1), *sent(ME), stored(2, account="B"), *sent(ME, account="B")]
    assert {m.addresses for m in received(main)} == {frozenset()}
    alias = "alias@example.org"
    a = [stored(1), *sent(ME, ME, alias)]
    b = [stored(2, account="B"), *sent("you@example.net", "you@example.net", alias, account="B")]
    assert [m.addresses for m in received(a + b)] == [{ME}, {"you@example.net"}]


@pytest.mark.parametrize("none", [0, -1])
def test_mail_in_no_thread_is_not_one_thread(none):
    two = received([stored(1, thread=none), stored(5, thread=none), *sent(ME)])
    got = match([gmail(10, "Lunch")], two)
    assert (got.matches, got.ambiguous) == ((), 1)


def test_the_owners_own_reply_is_not_what_was_looked_at():
    thread = received([stored(1), stored(5, ME, sent=True)])
    assert keys([gmail(10, "Lunch")], thread) == ["1"]


def test_what_is_taken_from_the_index_does_not_show_its_text():
    shown = repr(received([stored(1), stored(5, ME, sent=True)]))
    assert "unch" not in shown
    assert "example" not in shown


# --- how long: an estimate ---


def test_the_look_lasts_until_the_next_event_of_any_app():
    seen = [other(35), gmail(10, "Lunch on Friday"), gmail(20, "Lunch on Friday")]
    assert exposures(seen, [LUNCH]) == [Exposure("m1", "gmail web", 10, 20, 2, 25)]


def test_a_long_silence_counts_only_up_to_the_cap():
    seen = [gmail(10, "Lunch on Friday"), other(9_999)]
    assert exposures(seen, [LUNCH])[0].estimated_s == LONGEST_LOOK_S


def test_a_glance_within_one_second_is_not_a_long_look():
    seen = [gmail(10, "Lunch on Friday"), other(10), other(610)]
    assert exposures(seen, [LUNCH])[0].estimated_s == 0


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

WEB = "gmail web"


def openings(n=20, apart=60):
    return [Opening(f"k{i}", i * apart) for i in range(n)]


def right(n):
    return [Match(f"k{i}", WEB, i * 60 + 2) for i in range(n)]


def strays(first, n):
    return [Match("z", WEB, i * 60 + 2) for i in range(first, first + n)]


@pytest.mark.parametrize(
    ("good", "bad", "opened", "passes"),
    [
        (16, 1, 20, True),
        (20, 0, 20, True),
        (15, 0, 20, False),
        (16, 2, 20, False),
        (16, 0, 16, False),
    ],
)
def test_the_bar(good, bad, opened, passes):
    got = score(right(good) + strays(good, bad), openings(opened), WEB, opened * 60)
    assert (got.right, got.wrong, got.missed) == (good, bad, opened - good - bad)
    assert got.passes is passes


def test_an_opening_matched_right_and_wrong_is_not_right():
    found = [Match("a", WEB, 1), Match("b", WEB, 30)]
    got = score(found, [Opening("a", 0)], WEB, 60)
    assert (got.right, got.wrong, got.missed) == (0, 1, 0)


def test_one_opened_message_taken_for_another_is_wrong():
    found = [Match("b", WEB, 30), Match("b", WEB, 70)]
    got = score(found, [Opening("a", 0), Opening("b", 60)], WEB, 120)
    assert (got.right, got.wrong) == (1, 1)


def test_every_wrong_message_counts_even_within_one_opening():
    found = right(16) + [Match(f"z{i}", WEB, 19 * 60 + i) for i in range(5)]
    got = score(found, openings(), WEB, 1200)
    assert (got.wrong, got.missed, got.passes) == (5, 3, False)


def test_a_late_sight_of_the_message_before_is_not_a_mistake():
    found = [Match("a", WEB, 5), Match("a", WEB, 61), Match("b", WEB, 63)]
    got = score(found, [Opening("a", 0), Opening("b", 60)], WEB, 120)
    assert (got.right, got.wrong, got.missed) == (2, 0, 0)


def test_always_naming_the_message_before_is_a_mistake_and_not_lateness():
    found = right(16) + [Match(f"k{i - 1}", WEB, i * 60 + 4) for i in range(16, 20)]
    got = score(found, openings(), WEB, 1200)
    assert (got.wrong, got.passes) == (3, False)  # k15 had been seen, so its echo is late


def test_a_sight_cut_to_the_second_belongs_to_the_opening_of_that_second():
    found = [Match("a", WEB, 1), Match("b", WEB, 60)]
    got = score(found, [Opening("a", 0), Opening("b", 60.8)], WEB, 120)
    assert (got.right, got.wrong) == (2, 0)


def test_only_this_client_and_the_session_itself_count():
    found = [Match("z", "mail app", 5), *(Match("z", WEB, t) for t in (-5, 60, 999))]
    got = score([*found, Match("a", WEB, 5)], [Opening("a", 0)], WEB, 60)
    assert (got.right, got.wrong) == (1, 0)


@pytest.mark.parametrize(
    ("opened", "end"),
    [
        ([Opening("a", 0), Opening("a", 60)], 120),
        ([Opening("a", 0), Opening("b", 9)], 60),
        ([Opening("a", 0)], 9),
    ],
    ids=["one message twice", "too close", "ended too soon"],
)
def test_a_session_that_cannot_be_scored_is_refused(opened, end):
    with pytest.raises(ValueError, match="session"):
        score([], opened, WEB, end)
