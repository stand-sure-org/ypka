from __future__ import annotations

from ypka.email.index import Message
from ypka.email.labels import REPLIED, UNANSWERED, replies

DAY = 86_400
NOW = 100 * DAY


def message(message_id: int, at: int, **kw: object) -> Message:
    fields: dict[str, object] = {
        "sender": "", "subject": "", "thread": 1, "sent": False, "inbox": False, "answered": False,
        "in_list": False, "unsubscribe": False, "refs": frozenset(), "account": "A",
    }  # fmt: skip
    return Message(message_id=message_id, at=at, **{**fields, **kw})  # type: ignore[arg-type]


def outcomes(*mail: Message, now: int = NOW) -> dict[int, tuple[str, int]]:
    return {x.message.message_id: (x.outcome, x.known_at) for x in replies(mail, now=now)}


def test_a_reply_is_known_when_it_is_sent() -> None:
    sent = message(2, 3 * DAY, sent=True, refs=frozenset({1}))
    assert outcomes(message(1, DAY), sent) == {1: (REPLIED, 3 * DAY)}


def test_no_reply_is_known_only_when_the_horizon_has_passed() -> None:
    assert outcomes(message(1, DAY)) == {1: (UNANSWERED, 8 * DAY)}


def test_a_late_reply_does_not_count() -> None:
    sent = message(2, 20 * DAY, sent=True, refs=frozenset({1}))
    assert outcomes(message(1, DAY), sent) == {1: (UNANSWERED, 8 * DAY)}


def test_only_the_message_answered_counts_not_the_whole_thread() -> None:
    sent = message(3, 3 * DAY, sent=True, refs=frozenset({1, 2}))
    got = outcomes(message(1, DAY), message(2, 2 * DAY), sent)
    assert got == {1: (UNANSWERED, 8 * DAY), 2: (REPLIED, 3 * DAY)}


def test_the_owner_answering_themselves_is_not_a_reply_to_older_mail() -> None:
    first = message(2, 2 * DAY, sent=True, refs=frozenset({1}))
    second = message(3, 3 * DAY, sent=True, refs=frozenset({1, 2}))
    assert outcomes(message(1, DAY), first, second) == {1: (REPLIED, 2 * DAY)}


def test_a_reply_with_a_slower_clock_still_counts() -> None:
    sent = message(2, DAY - 60, sent=True, refs=frozenset({1}))
    assert outcomes(message(1, DAY), sent) == {1: (REPLIED, DAY)}


def test_the_first_reply_sets_the_time() -> None:
    late = message(3, 4 * DAY, sent=True, refs=frozenset({1}))
    early = message(2, 2 * DAY, sent=True, refs=frozenset({1}))
    assert outcomes(message(1, DAY), late, early)[1] == (REPLIED, 2 * DAY)


def test_an_answered_flag_with_no_reply_found_has_no_time_so_it_is_left_out() -> None:
    assert outcomes(message(1, DAY, answered=True)) == {}


def test_an_answered_flag_with_a_late_reply_is_unanswered_in_time() -> None:
    sent = message(2, 20 * DAY, sent=True, refs=frozenset({1}))
    assert outcomes(message(1, DAY, answered=True), sent)[1][0] == UNANSWERED


def test_mail_younger_than_thirty_days_is_left_out() -> None:
    assert outcomes(message(1, NOW - 29 * DAY)) == {}
    assert len(outcomes(message(1, NOW - 30 * DAY))) == 1


def test_sent_mail_is_not_an_example() -> None:
    assert outcomes(message(1, DAY, sent=True)) == {}


def test_the_message_that_answers_the_other_is_the_later_whatever_the_clocks_say() -> None:
    first = message(2, DAY)
    second = message(1, DAY - 30, refs=frozenset({2}))
    sent = message(3, 3 * DAY, sent=True, refs=frozenset({1, 2}))
    got = outcomes(first, second, sent)
    assert got == {1: (REPLIED, 3 * DAY), 2: (UNANSWERED, 8 * DAY)}
