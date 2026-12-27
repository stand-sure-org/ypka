from datetime import UTC, datetime

from tests.digest.fakes import ev
from ypka.digest.group import group
from ypka.digest.items import Item, Ref
from ypka.digest.notes import Note
from ypka.digest.page import Digest, render


def item(text="Merged the parser", kind="done", project="alpha", **more):
    fields = {"hour": "1970-01-01 10", "sources": [1], "verdict": "supported"} | more
    return Item(project=project, kind=kind, text=text, **fields)


def page(*items, **more):
    fields = {
        "made": datetime(2026, 1, 2, 6, 5, tzinfo=UTC),
        "writer": "w",
        "checker": "c",
        "start_ms": 0,
        "end_ms": 7_200_000,
        "groups": [],
    } | more
    return render(Digest(items=list(items), **fields), UTC)


def test_the_page_is_left_out_of_the_next_digest():
    html = page()
    title = html.split("<title>")[1].split("</title>")[0]
    assert title == "ypka digest 2026-01-02 06:05"
    assert group([ev(1, f"{title} - Google Chrome", "words from the page")], UTC) == []


def test_waiting_comes_first_then_done_decided_open():
    html = page(
        item("o-item", "open"),
        item("d-item", "decided"),
        item("f-item"),
        item("w-item", "waiting on you", "beta"),
    )
    places = [html.index(f"{x}-item") for x in "wfdo"]
    assert places == sorted(places)
    assert "beta" in html[: places[0]]


def test_nothing_waiting_is_not_a_promise():
    html = page()
    assert html.count("None found in what was captured.") == 4


def test_everything_captured_is_escaped():
    evil = "<script>alert(1)</script>"
    settled = Note(2, "1970-01-01 11", "alpha", "done", evil, [1])
    groups = group([ev(1, evil, "x" * 20)], UTC)
    html = page(
        item(
            f"{evil} #6",
            "open",
            evil,
            settled_by=settled,
            sources=[9],
            refs={6: Ref("beta", evil, 'https://github.com/a/b/pull/6"><b>')},
        ),
        groups=groups,
        problems=[evil],
    )
    assert "<script" not in html
    assert '"><b>' not in html
    assert "default-src 'none'" in html


def test_a_named_number_has_its_title_and_link_once():
    ref = Ref("beta", "Fix the padding", "https://github.com/acme/beta/pull/61")
    html = page(item("Merged PR #61 and #7, then #61 again", refs={61: ref}))
    assert html.count("Fix the padding") == 1
    assert '<a href="https://github.com/acme/beta/pull/61">beta #61</a>' in html
    assert "PR “" not in html
    assert "#7, then #61 again" in html


def test_doubt_is_shown():
    settled = Note(2, "1970-01-01 11", "beta", "done", "Fixed it", [1])
    html = page(
        item("a", verdict="partly"), item("b", verdict=None), item("c", "open", settled_by=settled)
    )
    assert html.count("check this") == 1
    assert html.count("not checked") == 1
    assert "maybe settled at 11:00: Fixed it" in html


def test_each_item_has_its_own_id():
    html = page(item("a"), item("b", "open"))
    assert 'id="d1"' in html
    assert 'id="d2"' in html


def test_problems_are_at_the_top():
    html = page(item(), problems=["10:00-10:20 could not be read"])
    assert html.index("could not be read") < html.index("Waiting on you")


def test_coverage_names_the_gaps_and_what_no_item_mentions():
    groups = group([ev(1, "used"), ev(3, "unused window"), ev(5, "used")], UTC)
    html = page(item(sources=[1]), groups=groups, gaps=[(0, 3_600_000)])
    assert "Thu 00:00 to Thu 01:00" in html
    cover = html[html.index("Coverage") :]
    assert "unused window" in cover
    assert "used</li>" not in cover.replace("unused", "")
