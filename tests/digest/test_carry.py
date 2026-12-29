import json
from datetime import UTC, datetime, timedelta

import pytest

from tests.digest.fakes import FakeModel, ev, note
from tests.digest.test_run import FakeGitHub, add, make
from ypka.digest import carry
from ypka.digest.facts import Facts
from ypka.digest.items import Item, Ref

DAY1 = datetime(1970, 1, 1, 6, tzinfo=UTC)
URL = "https://github.com/acme/alpha/pull/5"


def says(*notes):
    return {"items": list(notes)}


def page(result):
    return json.loads(result.path.with_suffix(".json").read_text())


def pending(result):
    return [i for i in page(result)["items"] if i["kind"] in ("waiting on you", "open")]


@pytest.fixture
def first(store, tmp_path):
    """A first page on which one thing waits."""
    add(store, ev(1, text="alpha PR #5 is ready, please merge"))
    return make(store, tmp_path, now=DAY1, notes=says(note("Merge PR #5", "waiting on you")))


def second(store, tmp_path, days=1, minute=1500, **replies):
    add(store, ev(minute, text="something else was on the screen"))
    return make(store, tmp_path, now=DAY1 + timedelta(days=days), **replies)


def test_what_waits_stays_until_something_settles_it(first, store, tmp_path):
    for days in (1, 2, 3):
        [row] = pending(second(store, tmp_path, days, 1500 * days))
        assert (row["text"], row["since"], row["carried"]) == ("Merge PR #5", "1970-01-01 00", True)
        assert row["verdict"] == "supported"


def test_done_and_decided_items_are_not_repeated(store, tmp_path):
    add(store, ev(1))
    make(store, tmp_path, now=DAY1, notes=says(note("A", "done"), note("B", "decided")))
    texts = [i["text"] for i in page(second(store, tmp_path))["items"]]
    assert texts == ["Merged the parser"]


def test_github_settles_an_item_from_an_earlier_page(store, tmp_path):
    def hub(state):
        return FakeGitHub(Facts(known={("acme/alpha", 5): Ref("acme/alpha", "T", URL, state, 5)}))

    add(store, ev(1, text="alpha PR #5 is ready, please merge"))
    asks = says(note("Merge PR #5", "waiting on you"))
    make(store, tmp_path, now=DAY1, notes=asks, github=hub("open"))
    github = hub("merged")
    result = second(store, tmp_path, github=github)
    assert github.wanted == [("acme/alpha", 5)]
    assert pending(result) == []
    [row] = [i for i in page(result)["items"] if i["text"] == "Merge PR #5"]
    assert (row["kind"], row["refs"][0]["state"]) == ("done", "merged")
    again = second(store, tmp_path, 2, 3000)
    assert "Merge PR #5" not in again.path.read_text()


def test_the_same_work_is_one_item_that_keeps_the_older_words(first, store, tmp_path):
    result = second(
        store,
        tmp_path,
        notes=says(note("PR #5 needs your merge", "waiting on you")),
        same={"same_as": 1},
    )
    [row] = pending(result)
    assert (row["text"], row["was"]) == ("PR #5 needs your merge", ["Merge PR #5"])
    assert (row["since"], row["carried"]) == ("1970-01-01 00", False)
    assert "Merge PR #5" in result.path.read_text()


@pytest.mark.parametrize("reply", [{"same_as": 0}, {"same_as": 9}, {"same_as": -1}, "{"])
def test_two_items_stay_two_when_in_doubt(first, store, tmp_path, reply):
    asks = says(note("Install the parser", "waiting on you"))
    assert len(pending(second(store, tmp_path, notes=asks, same=reply))) == 2


def test_what_waits_is_not_hidden_behind_what_is_open(first, store, tmp_path):
    asks = says(note("PR #5 is being tested", "open"))
    rows = pending(second(store, tmp_path, notes=asks, same={"same_as": 1}))
    assert sorted(i["kind"] for i in rows) == ["open", "waiting on you"]


def test_a_later_note_only_marks_it(first, store, tmp_path):
    [row] = pending(second(store, tmp_path, settled={"settled_by": 1}))
    assert row["maybe_settled_by"] == "Merged the parser"
    [row] = pending(second(store, tmp_path, 1.5, 2300))
    assert row["maybe_settled_by"] == "Merged the parser"  # and the mark stays
    [row] = pending(second(store, tmp_path, 4, 5800))
    assert row["text"] == "Merge PR #5"  # one model's guess does not end it early


@pytest.mark.parametrize(
    ("text", "over", "stays"),
    [
        ("The merge of #5 is finished", {"over": "yes"}, False),
        ("The merge of #5 is finished", {"over": "no"}, True),
        ("The merge of #5 is finished", "{", True),
        ("Another merge is finished", {"over": "yes"}, True),  # only a word that says little
        ("Painted a fence in alpha", {"over": "yes"}, True),  # only the project in common
    ],
)
def test_what_is_surely_over_is_shown_once(first, store, tmp_path, text, over, stays):
    replies = {"notes": says(note(text)), "settled": {"settled_by": 1}, "over": over}
    result = second(store, tmp_path, **replies)
    assert len(pending(result)) == 1  # still shown, with the note that settles it
    assert ("probably settled" in result.path.read_text()) is not stays
    assert len(pending(second(store, tmp_path, 1.5, 2300))) == stays


def test_after_a_week_without_a_sign_it_is_named_once_more(first, store, tmp_path):
    result = second(store, tmp_path, 8, 11_000)
    assert pending(result) == []
    assert page(result)["gone_quiet"] == ["Merge PR #5"]
    assert "Gone quiet" in result.path.read_text()
    assert page(second(store, tmp_path, 9, 12_500))["gone_quiet"] == []


def test_pages_from_before_the_carry_over_all_count(store, tmp_path):
    old = {"project": "alpha", "kind": "open", "hour": "1970-01-01 00", "verdict": "partly"}
    old |= {"maybe_settled_by": None, "refs": [], "id": "d1"}
    (tmp_path / "pages").mkdir()
    for n, text in enumerate(("Older", "Newer"), 1):
        doc = {"start_ms": 0, "end_ms": 1, "items": [old | {"text": text}]}
        (tmp_path / f"pages/1970-01-01-00000{n}.json").write_text(json.dumps(doc))
    (tmp_path / "pages/1970-01-01-000009.json").write_text("{")
    items, problems = carry.load(tmp_path / "pages", {})
    assert [i.text for i in items] == ["Newer", "Older"]
    assert len(problems) == 1
    assert "could not be read" in second(store, tmp_path).path.read_text()
    items, problems = carry.load(tmp_path / "pages", {})
    assert ([i.text for i in items], problems) == (["Newer", "Older"], [])


@pytest.mark.parametrize("bad", [{"text": None}, {"hour": 7}, {"refs": ["?"]}, {"refs": 1}, "?"])
def test_a_bad_item_costs_only_itself(first, store, tmp_path, bad):
    """It neither drops its page nor brings back what older pages held."""
    result = second(store, tmp_path)
    path = result.path.with_suffix(".json")
    doc = page(result)
    [good] = pending(result)
    doc["items"] = [good | bad if isinstance(bad, dict) else bad, good | {"text": "Still here"}]
    path.write_text(json.dumps(doc))
    third = second(store, tmp_path, 2, 3000)
    assert [i["text"] for i in pending(third)] == ["Still here"]
    [problem] = page(third)["problems"]
    assert "1 item(s) of an earlier page could not be read" in problem


def test_a_joined_item_still_asks_github_about_the_earlier_pull_request(store, tmp_path):
    def hub(*refs):
        return FakeGitHub(Facts(known={("acme/alpha", r.number): r for r in refs}))

    def ref(n, state):
        return Ref("acme/alpha", f"T{n}", URL.replace("/5", f"/{n}"), state, n)

    add(store, ev(1, text="alpha PR #5 is ready, please merge"))
    asks = says(note("Merge PR #5", "waiting on you"))
    make(store, tmp_path, now=DAY1, notes=asks, github=hub(ref(5, "open")))
    add(store, ev(1500, text="alpha PR #7 is ready, please merge"))
    github = hub(ref(5, "closed"), ref(7, "open"))
    github.reply.awaiting = [ref(5, "open")]
    result = make(
        store,
        tmp_path,
        now=DAY1 + timedelta(days=1),
        notes=says(note("Merge PR #7", "waiting on you")),
        same={"same_as": 1},
        github=github,
    )
    assert sorted(github.wanted) == [("acme/alpha", 5), ("acme/alpha", 7)]
    # The earlier words do not hide a pull request that waits by itself.
    assert {i["text"] for i in pending(result)} == {"Merge PR #7", "Review #5"}
    assert "alpha #5</a>, closed" in result.path.read_text()
    # And the older pull request does not keep the item once its own is merged.
    github = hub(ref(5, "open"), ref(7, "merged"))
    last = second(store, tmp_path, 2, 3000, github=github)
    assert "Merge PR #7" not in [i["text"] for i in pending(last)]


def test_a_model_does_not_overrule_github(store, tmp_path):
    ref = Ref("acme/alpha", "T", URL, "open", 5)
    github = FakeGitHub(Facts(known={("acme/alpha", 5): ref}, awaiting=[ref]))
    add(store, ev(1, text="alpha PR #5 is ready, please merge"))
    asks = says(note("Merge PR #5", "waiting on you"))
    make(store, tmp_path, now=DAY1, github=github, notes=asks)
    says_over = {"settled": {"settled_by": 1}, "over": {"over": "yes"}}
    done = says(note("The merge of #5 is finished"))
    for days in (2, 3):
        result = second(store, tmp_path, days, 1500 * days, github=github, notes=done, **says_over)
        [row] = pending(result)
        assert (row["text"], row["probably_settled"]) == ("Merge PR #5", False)


def test_earlier_items_stand_with_their_kind_and_none_found_means_none(first, store, tmp_path):
    html = second(store, tmp_path).path.read_text()
    waiting = html.split("<h2>")[1]
    assert waiting.startswith("Waiting on you")
    assert "From earlier pages" in waiting
    assert "Merge PR #5" in waiting
    assert "None found" not in waiting


def test_earlier_items_are_not_joined_to_each_other():
    rows = [Item("alpha", "open", t, "h", [], since="h", carried=True) for t in ("One", "Two")]
    model = FakeModel(same={"same_as": 1})
    items = []
    carry.join(items, rows, model)
    assert (len(items), model.asked) == (2, [])


def test_github_s_own_items_are_asked_for_afresh(store, tmp_path):
    waits = FakeGitHub(Facts(awaiting=[Ref("acme/alpha", "T", URL, "open", 5)]))
    add(store, ev(1))
    assert len(pending(make(store, tmp_path, now=DAY1, github=waits))) == 1
    assert pending(second(store, tmp_path, github=FakeGitHub(Facts()))) == []


def test_only_a_listed_repository_is_asked_about_again():
    def one(url):
        refs = {5: Ref("alpha", "T", url)}
        return Item("alpha", "open", "x", "h", [], refs=refs, since="h", carried=True)

    rows = [one(URL), one("https://github.com/private/words/pull/5"), one("https://x.test/")]
    assert carry.wanted(rows, ["Acme/Alpha"]) == [("Acme/Alpha", 5)]


def test_the_same_words_need_no_model():
    old = Item("alpha", "open", "Same", "1970-01-01 00", [], since="1970-01-01 00", carried=True)
    rows = [Item("alpha", "open", "Same", "1970-01-02 00", [1])]
    model = FakeModel()
    carry.join(rows, [old], model)
    assert (len(rows), rows[0].since, rows[0].was, model.asked) == (1, "1970-01-01 00", [], [])
