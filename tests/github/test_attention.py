import json

import pytest

from tests.github.fakes import dependabot, leaked, run, scanned
from ypka.github.api import GitHub
from ypka.github.attention import attention

REPO = "acme/beta"


@pytest.fixture
def beta(hub):
    hub.quiet(REPO)
    return hub


def ask(hub, *repos):
    return attention(GitHub({"YPKA_GITHUB_TOKEN": "t"}, hub.base), repos or [REPO])


def found(hub, what=None):
    return [a["key"] for a in ask(hub)["alerts"] if what in (None, a["what"])]


def test_nothing_needs_attention(beta):
    assert ask(beta) == {"alerts": [], "unread": [], "off": []}


def test_a_failing_main_branch(beta):
    beta.runs(REPO, run(1, "failure", number=77, name="CI"), run(2))
    beta.workflows(REPO, 1, 2)
    [alert] = ask(beta)["alerts"]
    assert alert == {
        "repo": REPO,
        "what": "main",
        "key": "1",
        "title": "CI",
        "level": "",
        "url": f"https://github.com/{REPO}/actions/runs/77",
    }


@pytest.mark.parametrize(
    ("newer", "fails"),
    [("success", False), ("cancelled", True), ("skipped", True), ("timed_out", True)],
)
def test_the_last_run_that_decided_counts(beta, newer, fails):
    beta.runs(REPO, run(1, newer, "2026-01-03"), run(1, "failure", "2026-01-02"))
    beta.workflows(REPO, 1)
    assert bool(found(beta)) is fails


def test_a_run_by_hand_can_mend_a_failed_push(beta):
    beta.runs(REPO, run(1, "failure", "2026-01-02"))
    beta.runs(REPO, run(1, "success", "2026-01-03"), event="workflow_dispatch")
    beta.workflows(REPO, 1)
    assert found(beta) == []


def test_a_workflow_that_is_gone_does_not_fail_for_ever(beta):
    beta.runs(REPO, run(1, "failure"), run(2, "failure"))
    beta.workflows(REPO, 2, off=[1])
    assert found(beta) == ["2"]


def test_the_default_branch_may_have_any_name(hub):
    hub.quiet(REPO, branch="a%2Fb")
    hub.answers[f"/repos/{REPO}"] = (200, {"default_branch": "a/b"})
    hub.runs(REPO, run(1, "failure"), branch="a%2Fb")
    hub.workflows(REPO, 1)
    assert found(hub) == ["1"]


def test_serious_dependabot_alerts(beta):
    beta.alerts(REPO, "dependabot", dependabot(4, "critical", "left-pad", "It\nruns away"))
    [alert] = ask(beta)["alerts"]
    assert (alert["key"], alert["level"]) == ("4", "critical")
    assert alert["title"] == "left-pad: It runs away"
    assert alert["url"] == f"https://github.com/{REPO}/security/dependabot/4"


def test_a_code_alert_is_serious_by_its_security_level_first(beta):
    """CodeQL calls a high one a warning, and other tools call a low one an error."""
    beta.alerts(
        REPO,
        "code",
        scanned(1, "high", "warning"),
        scanned(2, "low", "error"),
        scanned(3, "critical", "error"),
        scanned(4, None, "error"),
        scanned(5, None, "warning"),
    )
    assert found(beta, "code") == ["1", "3", "4"]
    assert ask(beta)["alerts"][0]["url"].endswith("/security/code-scanning/1")


def test_a_secret_alert_never_holds_the_secret(beta):
    beta.alerts(REPO, "secret", leaked(9))
    reply = ask(beta)
    assert reply["alerts"][0]["title"] == "Some API Key"
    assert "THE-SECRET-ITSELF" not in json.dumps(reply)


@pytest.mark.parametrize(
    ("what", "status", "message"),
    [
        ("code", 403, "Code Security must be enabled for this repository to use code scanning."),
        ("code", 403, "Code scanning is not enabled for this repository. Please enable it."),
        ("code", 404, "no analysis found"),
        ("dependabot", 403, "Dependabot alerts are disabled for this repository."),
        ("secret", 404, "Secret scanning is disabled on this repository."),
    ],
)
def test_what_is_not_turned_on_is_not_a_failure(beta, what, status, message):
    beta.refuse(REPO, what, message, status)
    assert ask(beta) == {"alerts": [], "unread": [], "off": [{"repo": REPO, "what": what}]}


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (403, "Resource not accessible by personal access token"),
        (403, "API rate limit exceeded"),
        (404, "Not Found"),
        (403, None),
        (500, "is disabled"),
    ],
)
def test_any_other_refusal_is_unread(beta, status, message):
    beta.refuse(REPO, "code", message, status)
    beta.alerts(REPO, "secret", leaked(9))
    reply = ask(beta)
    assert [(u["repo"], u["what"]) for u in reply["unread"]] == [(REPO, "code")]
    assert reply["unread"][0]["why"]
    assert str(message) not in reply["unread"][0]["why"]
    assert reply["off"] == []
    assert len(reply["alerts"]) == 1  # the others were still asked


def test_a_repository_that_cannot_be_read_does_not_spoil_the_next(beta):
    beta.runs(REPO, run(1, "failure"))
    beta.workflows(REPO, 1)
    reply = ask(beta, "acme/gone", "acme/../x", REPO)
    assert {u["repo"] for u in reply["unread"]} == {"acme/gone", "acme/../x"}
    assert len(reply["unread"]) == 8
    assert len(reply["alerts"]) == 1


def test_an_archived_repository_needs_nothing(hub):
    hub.answers[f"/repos/{REPO}"] = (200, {"default_branch": "main", "archived": True})
    assert ask(hub) == {"alerts": [], "unread": [], "off": []}
    assert len(hub.asked) == 1


def test_a_list_that_was_cut_says_so(beta):
    beta.alerts(REPO, "dependabot", *(dependabot(n) for n in range(1, 101)))
    reply = ask(beta)
    assert len(reply["alerts"]) == 100
    assert reply["unread"] == [{"repo": REPO, "what": "dependabot", "why": "only the first 100"}]


def test_a_reply_of_another_shape_is_unread(beta):
    beta.answers[f"/repos/{REPO}/actions/workflows?per_page=100"] = (200, [])
    beta.runs(REPO, run(1, "failure"))
    beta.alerts(REPO, "code", {"number": 1}, {"number": 2, "rule": "?"})
    assert [u["what"] for u in ask(beta)["unread"]] == ["main", "code"]


def test_it_only_reads(beta):
    ask(beta)
    assert {method for method, _, _ in beta.asked} == {"GET"}
