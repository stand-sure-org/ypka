"""What needs attention, from page to page: new ones by name, old ones as a count."""

import json
from datetime import UTC, datetime, timedelta

from tests.digest.fakes import ev
from tests.digest.test_run import FakeGitHub, add, make
from ypka.digest.attention import Alert, Attention
from ypka.digest.facts import Facts

DAY1 = datetime(1970, 1, 1, 6, tzinfo=UTC)


def alert(key="1", what="dependabot", repo="acme/alpha", title="", level="high"):
    return Alert(repo, what, key, title or f"{what} {key}", level, f"https://github.com/{repo}")


class Days:
    def __init__(self, store, tmp_path):
        self.store, self.dir, self.day = store, tmp_path, 0

    def page(self, *alerts, unread=(), off=(), asked=True):
        """The next day's page, its section and its record."""
        add(self.store, ev(1 + 1440 * self.day))
        found = Attention(list(alerts), set(unread), list(off)) if asked else None
        github = FakeGitHub(Facts(attention=found))
        now = DAY1 + timedelta(days=self.day)
        result = make(self.store, self.dir, now=now, github=github)
        self.day += 1
        self.html = result.path.read_text()
        self.record = json.loads(result.path.with_suffix(".json").read_text())["attention"]
        _, _, after = self.html.partition("<h2>Needs attention on GitHub</h2>")
        return after.partition("<h2>")[0]


def test_a_new_alert_is_named_and_an_old_one_is_a_count(store, tmp_path):
    days = Days(store, tmp_path)
    assert "dependabot 1" in days.page(alert("1"))
    second = days.page(alert("1"), alert("2"))
    assert "dependabot 1" not in second
    assert "dependabot 2" in second
    assert "1 Dependabot alert" in second
    third = days.page(alert("1"), alert("2"))
    assert "dependabot 2" not in third
    assert "2 Dependabot alerts" in third


def test_what_failed_again_is_new_again(store, tmp_path):
    days = Days(store, tmp_path)
    main = alert("5", "main", title="CI", level="")
    assert "CI" in days.page(main)
    assert "None found" in days.page()
    assert "CI" in days.page(main)


def test_a_day_without_an_answer_makes_nothing_new(store, tmp_path):
    days = Days(store, tmp_path)
    days.page(alert("1"))
    days.page(unread=[("acme/alpha", "dependabot")])
    assert "dependabot 1" not in days.page(alert("1"))
    assert days.page(asked=False) == ""  # not known, so the page does not say "none"
    assert days.record is None
    assert "dependabot 1" not in days.page(alert("1"))


def test_what_could_be_read_only_now_is_new(store, tmp_path):
    days = Days(store, tmp_path)
    days.page(unread=[("acme/alpha", "secret")])
    assert "secret 9" in days.page(alert("9", "secret"))


def test_one_line_for_each_repository_with_new_ones_first(store, tmp_path):
    days = Days(store, tmp_path)
    days.page(alert("1", repo="acme/alpha"))
    text = days.page(
        alert("1", repo="acme/alpha"),
        alert("2", repo="acme/zeta", level="high", title="Later"),
        alert("3", repo="acme/zeta", level="critical", title="Sooner"),
        alert("4", "main", repo="acme/zeta", title="CI", level=""),
    )
    assert text.count("<li>") == 2
    places = [text.index(w) for w in ("zeta", "CI", "Sooner", "Later", "alpha")]
    assert places == sorted(places)


def test_what_did_not_fit_is_named_on_the_next_page(store, tmp_path):
    days = Days(store, tmp_path)
    alerts = [alert(str(n), title=f"T{n}.") for n in range(1, 10)]

    def named(text):
        return [n for n in range(1, 10) if f"T{n}." in text]

    first = days.page(*alerts)
    assert (named(first), "4 more new" in first) == ([1, 2, 3, 4, 5], True)
    second = days.page(*alerts)
    assert (named(second), "5 Dependabot alerts" in second) == ([6, 7, 8, 9], True)
    third = days.page(*alerts)
    assert (named(third), "9 Dependabot alerts" in third) == ([], True)


def test_what_is_off_is_told_without_alarm(store, tmp_path):
    days = Days(store, tmp_path)
    days.page(off=[("acme/alpha", "code"), ("acme/beta", "code")])
    assert "code scanning in 2" in days.html.split("<h2>Coverage</h2>")[1]
    assert "Problems" not in days.html


def test_words_from_github_are_escaped(store, tmp_path):
    days = Days(store, tmp_path)
    days.page(alert(title="<script>alert(1)</script>"))
    assert "<script" not in days.html


def test_without_github_there_is_no_section(store, tmp_path):
    add(store, ev(1))
    assert "Needs attention" not in make(store, tmp_path).path.read_text()
