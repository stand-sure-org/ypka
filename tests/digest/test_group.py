from datetime import UTC

from ypka.digest.group import PAGE_TITLE, gaps, group
from ypka.digest.store import HOUR_MS, Event

MIN = 60_000


def ev(minute, title="repo", text="", app="Ghostty", url=""):
    return Event(f"{minute:06}", int(minute * MIN), app, title, url, text)


def one(*events):
    [g] = group(events, UTC)
    return g


def test_one_window_in_one_hour_is_one_group():
    groups = group([ev(1), ev(2, "other"), ev(3), ev(61)], UTC)
    assert [(g.id, g.hour[-2:], g.title, g.events) for g in groups] == [
        (1, "00", "repo", 2),
        (2, "00", "other", 1),
        (3, "01", "repo", 1),
    ]


def test_minutes_run_to_the_next_event_but_not_through_a_break():
    assert one(ev(0), ev(2), ev(40)).minutes == 2 + 3 + 0.5


def test_a_spinner_in_the_title_does_not_split_the_group():
    assert one(ev(1, "⠋ build"), ev(2, "✳ build")).title == "build"


def test_only_new_lines_are_kept_and_padding_is_squeezed():
    g = one(
        ev(1, text="first line of output\nshort"),
        ev(2, text="first line   of output\nsecond line here"),
    )
    assert g.lines == ["first line of output", "second line here"]


def test_a_ticking_clock_is_not_a_new_line():
    g = one(
        ev(1, text="Working for 12s, 3.1k tokens, 40%"),
        ev(2, text="Working for 95s, 9.8k tokens, 71%"),
    )
    assert len(g.lines) == 1


def test_lines_that_differ_by_a_number_are_two_results():
    assert len(one(ev(1, text="merged pull request #61\nmerged pull request #62")).lines) == 2


def test_the_same_line_in_another_app_is_kept():
    a, b = group(
        [ev(1, text="a line in both apps"), ev(2, app="Chrome", text="a line in both apps")], UTC
    )
    assert a.lines == b.lines


def test_the_digest_page_does_not_feed_the_next_digest():
    assert group([ev(1, f"{PAGE_TITLE} 2026-01-01 - Chrome", text="yesterday's words")], UTC) == []


def test_a_url_loses_its_query_and_fragment():
    assert one(ev(1, url="https://x.test/p?token=abc#frag")).url == "https://x.test/p"


def test_gaps_of_an_hour_are_named_at_the_edges_too():
    events = [ev(70), ev(80), ev(200)]
    assert gaps(events, 0, 5 * HOUR_MS) == [
        (0, 70 * MIN),
        (80 * MIN, 200 * MIN),
        (200 * MIN, 300 * MIN),
    ]
    assert gaps([], 0, HOUR_MS) == [(0, HOUR_MS)]
