import pytest

from tests.github.fakes import pull
from ypka.github.api import GitHub

TOKENS = {"YPKA_GITHUB_TOKEN": "t-default"}


def api(hub, env=TOKENS):
    return GitHub(env, hub.base)


@pytest.mark.parametrize(
    ("doc", "kind", "state"),
    [
        ({"state": "open", "pull_request": {"merged_at": None}}, "pull", "open"),
        ({"state": "open", "draft": True, "pull_request": {}}, "pull", "draft"),
        ({"state": "closed", "pull_request": {"merged_at": "2026-01-01"}}, "pull", "merged"),
        ({"state": "closed", "draft": True, "pull_request": {"merged_at": None}}, "pull", "closed"),
        ({"state": "open"}, "issue", "open"),
        ({"state": "closed"}, "issue", "closed"),
        ({"state": "a new one"}, "issue", "unknown"),
    ],
)
def test_the_state_is_github_s(hub, doc, kind, state):
    hub.issue("acme/beta", 6, title="Fix\nthe table", **doc)
    [fact] = api(hub).look_up([("acme/beta", 6)])
    assert (fact["kind"], fact["state"], fact["title"]) == (kind, state, "Fix the table")
    path = "pull" if kind == "pull" else "issues"
    assert fact["url"] == f"https://github.com/acme/beta/{path}/6"


@pytest.mark.parametrize("status", [301, 403, 404, 410, 500])
def test_no_answer_is_unknown_never_closed(hub, status):
    hub.issue("acme/beta", 6, status, state="closed")
    [fact] = api(hub).look_up([("acme/beta", 6)])
    assert (fact["state"], fact["title"]) == ("unknown", "")
    assert "/moved" not in hub.paths()  # a redirect would carry the token along


def test_an_answer_that_is_not_an_object_is_unknown(hub):
    hub.answers["/repos/acme/beta/issues/6"] = (200, ["?"])
    assert api(hub).look_up([("acme/beta", 6)])[0]["state"] == "unknown"


def test_github_that_cannot_be_reached_is_unknown():
    [fact] = GitHub(TOKENS, "http://127.0.0.1:1").look_up([("acme/beta", 6)])
    assert fact["state"] == "unknown"


def test_a_refused_token_is_named_and_does_not_spoil_the_other_owner(hub):
    hub.issue("acme/beta", 6, 401)
    hub.issue("an-owner/x", 1, state="open")
    env = {**TOKENS, "YPKA_GITHUB_TOKEN_AN_OWNER": "t-own"}
    bad, good = api(hub, env).look_up([("acme/beta", 6), ("an-owner/x", 1)])
    assert bad["why"].startswith("YPKA_GITHUB_TOKEN was refused")
    assert good["state"] == "open"


def test_no_other_token_is_borrowed(hub):
    [fact] = api(hub, {"GITHUB_TOKEN": "too strong"}).look_up([("acme/beta", 6)])
    assert fact["why"] == "YPKA_GITHUB_TOKEN is not set"
    assert hub.asked == []


def test_an_owner_can_have_a_token_of_its_own(hub):
    env = {**TOKENS, "YPKA_GITHUB_TOKEN_AN_OWNER": "t-own"}
    api(hub, env).look_up([("acme/beta", 6), ("an-owner/x", 1)])
    sent = {path: auth for _, path, auth in hub.asked}
    assert sent["/repos/acme/beta/issues/6"] == "Bearer t-default"
    assert sent["/repos/an-owner/x/issues/1"] == "Bearer t-own"


@pytest.mark.parametrize(
    "ref",
    [("acme", 1), ("acme/../x", 1), ("acme/..", 1), ("acme/b?x=1", 1), ("a/b", 0), ("a/b", 2**31)],
)
def test_a_name_that_is_not_a_repository_is_never_sent(hub, ref):
    [bad, good] = api(hub).look_up([ref, ("acme/beta", 6)])  # and it does not spoil the rest
    assert (bad["state"], "not a" in bad["why"]) == ("unknown", True)
    assert good["why"] == "not found, or the token may not see it"
    assert hub.paths() == ["/repos/acme/beta/issues/6"]


def test_a_refusal_is_told_from_a_missing_page(hub):
    hub.pulls("acme/beta", status=403)
    _, unread = api(hub).awaiting_review(["acme/beta", "acme/../x"], [])
    assert "permission" in unread["acme/beta"]
    assert "not a repository" in unread["acme/../x"]


def test_what_awaits_review(hub):
    hub.pulls("acme/beta", pull(1), pull(2, draft=True), pull(3, author="Robot[bot]"))
    hub.pulls("acme/gone", status=404)
    pulls, unread = api(hub).awaiting_review(["acme/beta", "acme/gone"], ["robot[bot]"])
    assert [(p["repo"], p["number"], p["state"]) for p in pulls] == [("acme/beta", 1, "open")]
    assert list(unread) == ["acme/gone"]


def test_a_long_list_is_read_to_its_end(hub):
    hub.pulls("acme/beta", *(pull(n) for n in range(1, 101)))
    hub.pulls("acme/beta", pull(101), page=2)
    pulls, unread = api(hub).awaiting_review(["acme/beta"], [])
    assert (len(pulls), unread) == (101, {})


def test_it_only_reads(hub):
    api(hub).look_up([("acme/beta", 6)])
    api(hub).awaiting_review(["acme/beta"], [])
    assert {method for method, _, _ in hub.asked} == {"GET"}
