import pytest

from tests.github.fakes import run
from ypka.github.api import GitHub
from ypka.github.pull import EMPTY, read_pull

REPO, SHA = "acme/beta", "c0ffee"
AT = f"/repos/{REPO}/pulls/6"


def changed(name="a.py", patch="@@ -1 +1 @@\n-a\n+b", **more):
    row = {"filename": name, "status": "modified", "additions": 1, "deletions": 1, "changes": 2}
    return row | ({"patch": patch} if patch is not None else {}) | more


def review(state, author="ada", commit=SHA, body="", at="2026-01-01"):
    user = {"login": author}
    return {"id": 1, "state": state, "user": user, "commit_id": commit, "body": body} | {
        "submitted_at": f"{at}T00:00:00Z"
    }


class Six:
    """Pull request 6, open, with one changed file and nothing else."""

    def __init__(self, hub):
        self.hub = hub
        self.main()
        self.files(changed())
        self.set("reviews")
        self.set("comments")
        self.hub.answers[f"/repos/{REPO}/issues/6/comments?per_page=100&page=1"] = (200, [])
        self.runs()

    def main(self, status=200, **more):
        doc = {"number": 6, "title": "Fix\nit", "body": "Because", "state": "open"}
        doc |= {"draft": False, "head": {"sha": SHA}, "changed_files": 1}
        self.hub.answers[AT] = (status, doc | more)

    def set(self, part, *rows, status=200):
        self.hub.answers[f"{AT}/{part}?per_page=100&page=1"] = (status, list(rows))

    def files(self, *rows):
        self.set("files", *rows)

    def runs(self, *rows, status=200, page=1):
        path = f"/repos/{REPO}/actions/runs?head_sha={SHA}&per_page=100&page={page}"
        rows = [{"status": "completed"} | r for r in rows]
        self.hub.answers[path] = (status, {"workflow_runs": rows})

    def read(self):
        reply = read_pull(GitHub({"YPKA_GITHUB_TOKEN": "t"}, self.hub.base), REPO, 6)
        assert reply["why"] == ""
        return reply["pull"]


@pytest.fixture
def six(hub):
    return Six(hub)


def test_what_it_changes(six):
    pull = six.read()
    assert (pull["title"], pull["body"], pull["head"]) == ("Fix it", "Because", SHA)
    [file] = pull["files"]
    assert (file["path"], file["patch"]) == ("a.py", "@@ -1 +1 @@\n-a\n+b")
    assert (pull["checks"], pull["review"], pull["remarks"]) == ("none", "none", [])
    assert pull["missing"] == {}


def test_only_get_is_sent(six):
    six.read()
    assert {method for method, _, _ in six.hub.asked} == {"GET"}


def test_a_pull_request_that_cannot_be_read_says_why(six):
    six.main(status=403)
    reply = read_pull(GitHub({"YPKA_GITHUB_TOKEN": "t"}, six.hub.base), REPO, 6)
    assert reply["pull"] is None
    assert "permission" in reply["why"]


@pytest.mark.parametrize(
    ("runs", "checks"),
    [
        ([run(1), run(2)], "passed"),
        ([run(1), run(2, "skipped")], "passed"),
        ([run(1), run(2, "failure", name="CI")], "failed"),
        ([run(1, "cancelled")], "failed"),
        ([run(1, "action_required")], "failed"),
        ([run(1, "a new word")], "failed"),
        ([run(1), run(2, None) | {"status": "in_progress"}], "running"),
        ([run(1, "failure"), run(2, None) | {"status": "queued"}], "failed"),
        ([run(1, "failure", "2026-01-01"), run(1, "success", "2026-01-02")], "passed"),
        ([run(1, "skipped")], "none"),
        # One workflow, started by the push and by the pull request.
        (
            [run(1, "failure"), run(1, at="2026-01-02") | {"event": "pull_request"}],
            "failed",
        ),
    ],
)
def test_checks(six, runs, checks):
    six.runs(*runs)
    pull = six.read()
    assert pull["checks"] == checks
    assert bool(pull["failed"]) is (checks == "failed")


def test_a_failed_check_on_the_second_page_counts(six):
    six.runs(*[run(1, "success")] * 100)
    six.runs(run(2, "failure"), page=2)
    assert six.read()["checks"] == "failed"


def test_checks_are_not_known_when_there_are_more_than_are_read(six, monkeypatch):
    monkeypatch.setattr("ypka.github.pull.MAX_PAGES", 1)
    six.runs(*[run(1, "success")] * 100)
    pull = six.read()
    assert pull["checks"] == "unknown"
    assert "more" in pull["missing"]["checks"]


def test_checks_that_cannot_be_read_are_not_known(six):
    six.runs(status=403)
    pull = six.read()
    assert pull["checks"] == "unknown"
    assert "permission" in pull["missing"]["checks"]


@pytest.mark.parametrize(
    ("rows", "verdict"),
    [
        ([review("APPROVED")], "approved"),
        ([review("APPROVED", commit="older")], "approved an earlier commit"),
        ([review("COMMENTED")], "none"),
        ([review("APPROVED"), review("CHANGES_REQUESTED", "bob")], "asks for changes"),
        ([review("CHANGES_REQUESTED"), review("APPROVED", at="2026-01-02")], "approved"),
        ([review("CHANGES_REQUESTED"), review("COMMENTED", at="2026-01-02")], "asks for changes"),
        ([review("CHANGES_REQUESTED"), review("DISMISSED", at="2026-01-02")], "none"),
    ],
)
def test_the_last_word_of_each_reviewer_counts(six, rows, verdict):
    six.set("reviews", *rows)
    assert six.read()["review"] == verdict


def test_remarks_come_from_reviews_lines_and_the_talk(six):
    six.set("reviews", review("COMMENTED", body="One thing"), review("APPROVED"))
    six.set("comments", {"id": 2, "user": {"login": "bob"}, "path": "a.py", "body": "Why?"})
    path = f"/repos/{REPO}/issues/6/comments?per_page=100&page=1"
    six.hub.answers[path] = (200, [{"id": 3, "user": None, "body": "Hello"}])
    remarks = six.read()["remarks"]
    assert [(r["path"], r["text"]) for r in remarks] == [
        ("", "One thing"),
        ("a.py", "Why?"),
        ("", "Hello"),
    ]


def test_each_part_that_cannot_be_read_is_named(six):
    for part in ("files", "reviews", "comments"):
        six.set(part, status=500)
    pull = six.read()
    assert set(pull["missing"]) == {"files", "reviews", "remarks"}
    assert (pull["review"], pull["files"]) == ("unknown", [])


def test_a_change_that_github_does_not_show_is_marked(six):
    six.main(changed_files=5)
    six.files(
        changed("big.py", None),
        changed("moved.py", None, status="renamed", changes=0),
        changed("logo.png", None, changes=0, status="added", sha="abc"),
        changed("__init__.py", None, changes=0, status="added", sha=EMPTY),
    )
    pull = six.read()
    assert [f["shown"] for f in pull["files"]] == [False, True, False, True]
    assert "4 of 5" in pull["missing"]["files"]


def test_when_both_sorts_of_remarks_fail_both_reasons_are_kept(six):
    six.set("comments", status=403)
    six.hub.answers[f"/repos/{REPO}/issues/6/comments?per_page=100&page=1"] = (404, [])
    why = six.read()["missing"]["remarks"]
    assert "refused" in why
    assert "not found" in why
