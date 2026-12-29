"""Every message and address here is invented."""

import dataclasses
import json
import stat
from collections import Counter
from itertools import pairwise

import pytest

from tests.email.fakes import LISTED, OTHER, FakeIndex
from ypka.email import session
from ypka.email.exposure import Message, Sighting
from ypka.email.index import Message as Stored
from ypka.email.session import (
    ACTIONS,
    OPENED,
    Refused,
    check,
    corrected,
    delays,
    result,
    run,
    subjects,
    templates,
)

ME = "me@example.com"
GMAIL = "https://mail.google.com/mail/u/0/"
WORDS = subjects()


def stored(number, subject, **more):
    fields = {
        "message_id": number, "account": "A", "at": 0, "sender": "ann@example.org",
        "subject": subject, "thread": number, "in_list": False, "unsubscribe": False,
        "sent": False, "refs": frozenset(), "inbox": True, "answered": False,
    }  # fmt: skip
    return Stored(**fields | more)


def mailbox():
    own = stored(999, "Hello", sent=True, sender=ME)
    return [own, *(stored(n, s) for n, s in enumerate(WORDS.values(), 1))]


# --- the test mail is all there before the owner's time is used ---


def test_test_mail_that_is_all_there_is_found():
    assert set(check(mailbox())) == set(WORDS)


def test_subjects_are_distinct_even_without_reply_marks_and_capitals():
    assert len({session.plain(s) for s in WORDS.values()}) == len(WORDS)


def test_mail_sent_from_a_listed_account_is_refused():
    mail = [dataclasses.replace(m, sent=True) for m in mailbox()]
    with pytest.raises(Refused):
        check(mail)


@pytest.mark.parametrize(
    "spoil",
    [
        lambda mail: mail[:-1],
        lambda mail: [*mail, stored(500, "RE: " + WORDS["open one"])],
        lambda mail: [mail[0], *(dataclasses.replace(m, thread=7) for m in mail[1:])],
        lambda mail: mail[1:],  # nothing sent, so the account's address is not known
    ],
)
def test_mail_that_could_not_be_scored_is_refused(spoil):
    with pytest.raises(Refused):
        check(spoil(mailbox()))


def test_a_session_needs_only_its_own_messages():
    left = [m for m in mailbox() if m.subject != WORDS["gmail web trash"]]
    assert len(check(left, session.needed("openings", "gmail web"))) == 20
    assert len(check(left, session.needed("actions", "mail app"))) == 5
    with pytest.raises(Refused):
        check(left, session.needed("actions", "gmail web"))


# --- the session ---


class Mac:
    """A clock, a voice and a mailbox. ``react`` is what the owner does when something is said."""

    def __init__(self, react=lambda mac, text: None):
        self.now, self.said, self.react = 1000.0, [], react
        self.facts = {str(n): frozenset({"there", "inbox"}) for n in range(1, len(WORDS) + 1)}

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def say(self, text):
        self.said.append((self.now, text))
        self.react(self, text)
        self.now += 1

    def look(self):
        return dict(self.facts)


KEYS = {name: str(n) for n, name in enumerate(WORDS, 1)}


def go(tmp_path, mac, kind="openings", client="gmail web"):
    path = tmp_path / "log"
    run(path, client, kind, KEYS, mac.look, say=mac.say, clock=mac.clock, sleep=mac.sleep)
    return path


def lines(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_twenty_messages_are_opened_with_room_after_each(tmp_path):
    found = lines(go(tmp_path, Mac()))
    times = [x["at"] for x in found if x["what"] == "did"] + [found[-1]["at"]]
    assert found[-1]["what"] == "end"
    assert len(times) == 21
    assert min(b - a for a, b in pairwise(times)) >= 10


def test_the_owner_goes_back_to_the_list_well_before_the_next_opening(tmp_path):
    mac = Mac()
    go(tmp_path, mac)
    backs = [at for at, text in mac.said if text == session.BACK]
    opens = [at for at, text in mac.said if text.startswith("open ")]
    assert len(backs) == len(opens) == 20
    assert all(b > a for a, b in zip(opens, backs, strict=True))
    assert all(n - b >= 4 for b, n in zip(backs, opens[1:], strict=False))


@pytest.mark.parametrize("kind", ["openings", "actions"])
def test_what_the_owner_does_while_the_voice_still_speaks_counts(tmp_path, kind):
    mac = Mac()
    path = go(tmp_path, mac, kind)
    spoken = [at for at, text in mac.said if text in (*OPENED, *ACTIONS["gmail web"])]
    did = [x["at"] for x in lines(path) if x["what"] == "did"]
    assert all(d <= s for d, s in zip(did, spoken, strict=True))


def test_the_last_opening_ends_when_the_owner_is_done_and_not_with_the_watch(tmp_path):
    mac = Mac()
    path = go(tmp_path, mac)
    done = next(at for at, text in mac.said if text == session.DONE)
    assert session.span(path)[1] <= done
    assert mac.now - done >= session.WATCH_S


def test_openings_tell_how_late_the_index_shows_them_as_read(tmp_path):
    def react(mac, text):
        if text in OPENED[1:]:
            mac.facts[KEYS[text]] = frozenset({"there", "inbox", "read"})

    mac = Mac(react)
    mac.facts[KEYS["open one"]] = frozenset({"there", "inbox", "read"})  # read before the session
    out = result(go(tmp_path, mac), [], [])
    assert out["read"]["unread_before"] == 19
    assert out["read"]["shown"] == 19
    assert 0 <= out["read"]["median_s"] <= out["read"]["longest_s"] <= 5


def test_the_log_is_the_owners_alone_and_a_finished_one_is_never_replaced(tmp_path):
    path = go(tmp_path, Mac())
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    with pytest.raises(Refused):
        go(tmp_path, Mac())


def test_a_session_is_held_once_the_owner_is_done_even_if_its_log_is_cut(tmp_path):
    path = go(tmp_path, Mac())
    whole = path.read_text().splitlines()
    cut = next(n for n, line in enumerate(whole) if '"done"' in line)
    path.write_text("\n".join([*whole[: cut + 1], '{"what": "cha']))
    with pytest.raises(Refused):
        go(tmp_path, Mac())
    assert result(path, [], [])["opened"] == 20


def test_an_interrupted_session_can_be_done_again(tmp_path):
    def stop(mac, text):
        if text == "open three":
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        go(tmp_path, Mac(stop))
    assert lines(go(tmp_path, Mac()))[-1]["what"] == "end"


def test_the_repeat_opens_each_message_once_in_another_order(tmp_path):
    named = [x["name"] for x in lines(go(tmp_path, Mac(), kind="repeat")) if x["what"] == "did"]
    assert sorted(named) == sorted(session.OPENED)
    assert all(a != b for a, b in zip(named, session.OPENED, strict=True))
    assert not set(pairwise(named)) & set(pairwise(session.OPENED))


def test_the_repeat_is_refused_before_the_voice_if_a_message_is_read(tmp_path):
    """The index could not show then that the owner opened another one than was named."""
    mac = Mac()
    mac.facts[KEYS["open six"]] |= {"read"}
    with pytest.raises(Refused, match=r"^1 of"):
        go(tmp_path, mac, kind="repeat")
    assert mac.said == []


def test_the_repeat_needs_the_same_messages_and_no_others():
    assert session.needed("repeat", "gmail web") == session.needed("openings", "gmail web")


def test_a_session_does_not_start_before_the_index_can_be_read(tmp_path):
    mac = Mac()
    good, calls = mac.look, []

    def look():
        calls.append(1)
        if len(calls) < 3:
            raise session.IndexChanged("busy")
        return good()

    mac.look = look
    mac.facts[KEYS["open one"]] = frozenset({"there", "read"})
    path = go(tmp_path, mac)
    assert [x["what"] for x in lines(path)][:2] == ["start", "read before"]


def test_an_index_that_cannot_be_read_at_all_stops_it_before_the_voice(tmp_path):
    mac = Mac()

    def look():
        raise session.IndexChanged("gone")

    mac.look = look
    with pytest.raises(session.IndexChanged):
        go(tmp_path, mac)
    assert mac.said == []


def test_a_look_that_fails_is_counted_and_does_not_end_the_session(tmp_path):
    mac = Mac()
    good, calls = mac.look, []

    def look():
        calls.append(1)
        if len(calls) % 2 == 0:
            raise session.IndexChanged("busy")
        return good()

    mac.look = look
    end = lines(go(tmp_path, mac))[-1]
    assert end["failed_looks"] > 0


# --- how late the index shows an action ---


def test_the_delay_is_from_the_action_to_the_first_look_that_shows_it(tmp_path):
    def react(mac, text):
        if text == "archive":
            mac.archived_at = mac.now

    mac = Mac(react)
    key = KEYS["gmail web archive"]
    plain_look = mac.look

    def look():
        if mac.now >= getattr(mac, "archived_at", 1e12) + 30:
            mac.facts[key] = frozenset({"there", "read"})
        return plain_look()

    mac.look = look
    table = delays(go(tmp_path, mac, "actions"))
    assert set(table) == set(ACTIONS["gmail web"])
    assert table["trash"] == {}
    assert set(table["archive"]) == {"inbox off", "read on"}
    assert 25 <= table["archive"]["inbox off"] <= 35


def test_mail_that_vanishes_is_said_to_vanish_and_not_to_be_trashed(tmp_path):
    def react(mac, text):
        if text == "trash":
            del mac.facts[KEYS["gmail web trash"]]

    table = delays(go(tmp_path, Mac(react), "actions"))
    assert "there off" in table["trash"]
    assert "trash on" not in table["trash"]


def test_watching_goes_on_after_the_owner_is_done(tmp_path):
    mac = Mac()
    go(tmp_path, mac, "actions")
    done = next(at for at, text in mac.said if text == session.DONE)
    assert mac.now - done >= session.WATCH_S


# --- what may be printed ---


def seen(at, title, url=GMAIL, app="Google Chrome"):
    return Sighting(f"s{at}", at, app, url, title)


def test_a_title_is_shown_as_its_shape():
    title = f"{WORDS['open one']} - {ME} - Gmail - Google Chrome"
    assert templates([seen(1, title)], "gmail web") == {"<S> - <A> - Gmail - Google Chrome": 1}


@pytest.mark.parametrize("name", OPENED)
def test_every_test_subject_is_recognized(name):
    title = f"Re: {WORDS[name].upper()} | {ME} | Proton Mail"
    (shape,) = templates([seen(1, title, "https://mail.proton.me/u/0/inbox")], "proton web")
    assert shape == "<?> <S> | <A> | Proton Mail"


def test_no_other_word_of_a_title_gets_out():
    real = "Lab results for Zebulon"
    titles = [
        f"{WORDS['open one']} {real} (3) - boss@corp.example - Corp Mail - Google Chrome - Zeb",
        f"{real} - {ME} - Gmail",
        f"{WORDS['open one'][:9]}{real} - {ME} - Gmail",
    ]
    found = templates([seen(n, t) for n, t in enumerate(titles)], "gmail web")
    allowed = {*session.SHOWN, "<S>", "<A>", "<?>"}
    assert all(set(shape.split()) <= allowed for shape in found if shape != session.UNNAMED)
    assert found[session.UNNAMED] == 2


def test_other_apps_are_not_in_the_shapes():
    assert templates([seen(1, WORDS["open one"], None, "Ghostty")], "gmail web") == Counter()


def test_a_perfect_session_passes(tmp_path):
    path = go(tmp_path, Mac())
    names = {key: name for name, key in KEYS.items()}
    sights = [
        seen(int(x["at"]) + 2, f"{WORDS[names[x['message']]]} - {ME} - Gmail - Google Chrome")
        for x in lines(path)
        if x["what"] == "did"
    ]
    mail = [Message(k, k, frozenset({ME}), WORDS[n], 0) for n, k in KEYS.items()]
    out = result(path, sights, mail)
    assert out["passes"] is True
    assert (out["right"], out["wrong"], out["missed"]) == (20, 0, 0)
    assert "example" not in json.dumps(out)


def slips(tmp_path, instead, **more):
    """A session in which the owner opened another message than the one named, in some windows."""

    def react(mac, text):
        if text in KEYS:
            mac.facts[KEYS[instead.get(text, text)]] |= {"read"}

    return go(tmp_path, Mac(react), **more)


def test_a_message_opened_instead_of_the_one_named_becomes_the_key(tmp_path):
    slip = {"open one": "open eighteen", "open four": "open eleven"}
    path = slips(tmp_path, slip)
    assert corrected(path) == slip
    names = {key: name for name, key in KEYS.items()}
    sights = [
        seen(int(x["at"]) + 2, f"{WORDS[slip.get(n, n)]} - {ME} - Gmail - Google Chrome")
        for x in lines(path)
        if x["what"] == "did" and (n := names[x["message"]])
    ]
    mail = [Message(k, k, frozenset({ME}), WORDS[n], 0) for n, k in KEYS.items()]
    out = result(path, sights, mail)
    assert (out["passes"], out["right"], out["corrected"]) == (True, 20, slip)
    assert (out["as_named"]["right"], out["as_named"]["wrong"]) == (18, 2)


@pytest.mark.parametrize(
    "instead",
    [
        {},
        {"open six": "open two"},  # read already, so the index cannot tell
    ],
)
def test_the_key_stays_as_named_if_the_index_does_not_show_another(tmp_path, instead):
    assert corrected(slips(tmp_path, instead)) == {}


def test_two_messages_opened_early_in_one_window_do_not_change_its_key(tmp_path):
    def react(mac, text):
        for name in ("open nine", "open ten") if text == "open two" else (text,):
            if name in KEYS:
                mac.facts[KEYS[name]] |= {"read"}

    assert corrected(go(tmp_path, Mac(react))) == {}


def test_a_message_read_before_the_start_does_not_change_the_key(tmp_path):
    mac = Mac()
    mac.facts[KEYS["open nine"]] |= {"read"}
    assert corrected(go(tmp_path, mac)) == {}


def test_the_key_is_not_final_while_the_index_is_watched(tmp_path):
    path = go(tmp_path, Mac())
    session._watched(path)
    path.write_text("\n".join(path.read_text().splitlines()[:-1]) + "\n")
    with pytest.raises(Refused):
        session._watched(path)


def test_an_unfinished_session_is_not_scored(tmp_path):
    path = tmp_path / "log"
    path.write_text(json.dumps({"what": "start", "client": "gmail web", "at": 1}) + "\n")
    with pytest.raises(Refused):
        result(path, [], [])


# --- with a real, invented, index ---


def test_what_the_index_shows_of_each_message(tmp_path):
    fake = FakeIndex(tmp_path / "Envelope Index")
    fake.add(1, 10, inbox=True, read=1)
    fake.add(2, 10, flagged=1)
    fake.add(3, 10, sent=True)
    facts = session._look(fake.path, [LISTED])()
    assert facts == {"1": {"there", "inbox", "read"}, "2": {"there", "flagged"}}


def test_an_error_names_its_type_and_not_its_words(monkeypatch, capsys):
    def fail(args):
        raise ValueError("Lab results for Zebulon")

    monkeypatch.setattr(session, "_main", fail)
    assert session.main(["check"]) == 1
    assert "Zebulon" not in "".join(capsys.readouterr())


def test_mail_from_one_listed_account_to_the_other_is_found_where_it_arrived(tmp_path):
    fake = FakeIndex(tmp_path / "Envelope Index")
    fake.add(900, 5, sent=True, sender=ME, account=OTHER)
    for number, subject in enumerate(WORDS.values(), 1):
        fake.add(number, 10, subject=subject, sent=True)
        fake.add(number, 10, subject=subject, account=OTHER, inbox=True)
    account, keys = session.receiving(fake.path, [LISTED, OTHER], list(OPENED))
    assert account == OTHER
    assert keys == {name: str(n) for n, name in enumerate(OPENED, 1)}


def test_copies_left_where_it_was_sent_from_are_not_taken_for_received_mail(tmp_path):
    """Mail.app leaves some, without the label of sent mail."""
    fake = FakeIndex(tmp_path / "Envelope Index")
    for account in (LISTED, OTHER):
        fake.add(900 + len(account), 5, sent=True, sender=f"{account}@example.com", account=account)
    fake.add(950, 5, sent=True, sender="b@example.com", account=OTHER)
    fake.add(951, 5, sent=True, sender="b@example.com", account=OTHER)
    for number, subject in enumerate(WORDS.values(), 1):
        fake.add(number + 100, 10, subject=subject, read=1)
        fake.add(number, 11, subject=subject, account=OTHER, inbox=True)
    assert session.receiving(fake.path, [LISTED, OTHER], list(OPENED))[0] == OTHER


def test_with_no_account_that_received_them_the_session_is_refused(tmp_path):
    fake = FakeIndex(tmp_path / "Envelope Index")
    fake.add(900, 5, sent=True, sender=ME, account=OTHER)
    with pytest.raises(Refused):
        session.receiving(fake.path, [LISTED, OTHER], list(OPENED))
