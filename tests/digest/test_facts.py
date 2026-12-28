"""The digest's side of the GitHub module, over a real pipe to a real server process."""

import sys

import pytest

from tests.github.fakes import dependabot, pull
from ypka.digest.facts import GitHubModule

ENV = {"YPKA_GITHUB_TOKEN": "t", "SEESAW_NATS_CONSUMER_PASSWORD": "not for the module"}


@pytest.fixture(autouse=True)
def beta(hub):
    hub.quiet("acme/beta")


def module(base, repos=("acme/beta",), env=ENV):
    start = f"from ypka.github.server import main; main({base!r})"
    return GitHubModule(repos, ["robot[bot]"], env, [sys.executable, "-c", start])


def test_names_states_and_what_awaits_review(hub):
    hub.issue("acme/beta", 6, title="Fix it", state="closed", pull_request={"merged_at": "x"})
    hub.pulls("acme/beta", pull(7, "Next"), pull(8, author="robot[bot]"))
    facts = module(hub.base).facts([("acme/beta", 6), ("acme/beta", 9)])
    ref = facts.known["acme/beta", 6]
    assert (ref.title, ref.state, ref.repo) == ("Fix it", "merged", "acme/beta")
    assert [r.title for r in facts.awaiting] == ["Next"]
    assert ("acme/beta", 9) not in facts.known
    [problem] = facts.problems
    assert "no answer about 1 pull request(s) or issue(s) (not found" in problem


def test_nothing_to_look_up_still_asks_what_waits(hub):
    hub.pulls("acme/beta", pull(7))
    facts = module(hub.base).facts([])
    assert len(facts.awaiting) == 1
    assert not [p for p in hub.paths() if "/issues/" in p]


def test_a_repository_that_cannot_be_read_is_a_problem(hub):
    [problem] = module(hub.base).facts([]).problems
    assert "1 of 1" in problem


def test_a_failure_is_a_problem_and_never_an_exception(hub):
    problems = module(hub.base, env={}).facts([("acme/beta", 6)]).problems
    assert len(problems) == 3  # the names, what awaits review, and what needs attention
    assert all("YPKA_GITHUB_TOKEN is not set" in p for p in problems)
    broken = GitHubModule(["acme/beta"], [], ENV, ["/nowhere/python"])
    assert "GitHub could not be read" in broken.facts([]).problems[0]


def test_the_module_gets_its_own_tokens_and_no_other_secret():
    env = GitHubModule([], [], {**ENV, "YPKA_GITHUB_TOKEN_ACME": "u", "GITHUB_TOKEN": "v"}).env
    assert set(env) == {"YPKA_GITHUB_TOKEN", "YPKA_GITHUB_TOKEN_ACME"}


def test_a_late_failure_keeps_what_was_answered(hub):
    hub.issue("acme/beta", 6, state="open")
    hub.pulls("acme/beta", status=401)
    facts = module(hub.base).facts([("acme/beta", 6)])
    assert ("acme/beta", 6) in facts.known
    assert "refused" in facts.problems[0]


def test_an_early_failure_does_not_stop_the_other_question(hub):
    hub.issue("acme/beta", 6, status=401)
    hub.pulls("acme/beta", pull(7))
    facts = module(hub.base).facts([("acme/beta", 6)])
    assert len(facts.awaiting) == 1
    assert len(facts.problems) == 1


def test_any_failure_of_one_question_leaves_the_other(hub, monkeypatch):
    async def broken(*args):
        raise RuntimeError("words that are not for the page")

    monkeypatch.setattr(GitHubModule, "_known", broken)
    hub.pulls("acme/beta", pull(7))
    facts = module(hub.base).facts([("acme/beta", 6)])
    assert len(facts.awaiting) == 1
    assert "RuntimeError" in facts.problems[0]
    assert "not for the page" not in facts.problems[0]


def test_what_needs_attention(hub):
    hub.pulls("acme/beta")
    hub.alerts("acme/beta", "dependabot", dependabot(3, "critical"))
    hub.refuse("acme/beta", "code", "no analysis found", 404)
    hub.refuse("acme/beta", "secret", "Resource not accessible by personal access token")
    facts = module(hub.base).facts([])
    [alert] = facts.attention.alerts
    assert (alert.repo, alert.what, alert.key, alert.level) == (
        "acme/beta",
        "dependabot",
        "3",
        "critical",
    )
    assert facts.attention.off == [("acme/beta", "code")]
    assert facts.attention.unread == {("acme/beta", "secret")}
    [problem] = facts.problems
    assert "secret alerts in 1" in problem
    assert "permission" in problem


def test_not_known_is_not_nothing(hub, monkeypatch):
    async def broken(*args):
        raise TimeoutError

    monkeypatch.setattr(GitHubModule, "_attention", broken)
    hub.pulls("acme/beta", pull(7))
    facts = module(hub.base).facts([])
    assert facts.attention is None
    assert len(facts.awaiting) == 1
    [problem] = facts.problems
    assert "needs attention" in problem


def test_the_waiting_pull_requests_are_read(hub):
    hub.whole("acme/beta", 6)
    read, problems = module(hub.base).pulls([("acme/beta", 6)])
    assert read["acme/beta", 6]["files"][0]["path"] == "a.py"
    assert problems == []


def test_one_that_cannot_be_read_does_not_stop_the_next(hub):
    hub.whole("acme/beta", 6)
    read, [problem] = module(hub.base).pulls([("acme/beta", 5), ("acme/beta", 6)])
    assert list(read) == [("acme/beta", 6)]
    assert "1 waiting pull request(s) have no brief (not found" in problem


def test_none_is_read_when_the_module_does_not_start():
    broken = GitHubModule(["acme/beta"], [], ENV, ["/nowhere/python"])
    read, [problem] = broken.pulls([("acme/beta", 6)])
    assert read == {}
    assert "1 waiting" in problem


def test_past_the_most_the_rest_are_counted(hub, monkeypatch):
    monkeypatch.setattr("ypka.digest.facts.MOST_PULLS", 1)
    hub.whole("acme/beta", 6)
    read, [problem] = module(hub.base).pulls([("acme/beta", 6), ("acme/beta", 7)])
    assert len(read) == 1
    assert "only the first 1" in problem


def test_with_none_waiting_the_module_is_not_started():
    assert GitHubModule([], [], ENV, ["/nowhere/python"]).pulls([]) == ({}, [])
