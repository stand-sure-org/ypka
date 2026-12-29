"""The history run on invented mail: it peeks at nothing, runs once, and says little."""

from __future__ import annotations

import json
import random
import stat
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.email.fakes import DAY, LISTED, OTHER, FakeIndex
from ypka.email import history
from ypka.learn.eval import ThresholdMetrics

START = 1_500_000_000
SPAN = 400
NOW = START + (SPAN + 31) * DAY
SPLIT = START + int(0.3 * (SPAN - 1) * DAY)


def _mail(
    path: Path,
    *,
    late_seed: int = 1,
    stray: bool = False,
    days: int = SPAN,
    keep: Callable[[int, int], bool] = lambda number, at: True,
) -> Path:
    """Two messages a day. Friends asking a question are answered, six days later. ``late_seed``
    changes only what nobody could know at the split: later mail, and later answers.
    ``keep`` leaves messages out by number and time; replies have odd numbers."""
    fake = FakeIndex(path)
    early, late = random.Random(1), random.Random(late_seed)  # noqa: S311 - invented mail
    if stray:
        fake.add(9, START - 3000 * DAY)
    for i in range(2 * days - 1):
        at = START + i * DAY // 2
        chance = early if at < SPLIT else late
        friend, question = chance.random() < 0.4, chance.random() < 0.4
        sender = f"{'friend' if friend else 'shop'}{chance.randrange(6)}@secret.example"
        account = OTHER if i % 5 == 0 else LISTED
        subject = "hidden question" if question else "hidden notice"
        n = 10 + 2 * i
        if keep(n, at):
            fake.add(n, at, sender=sender, subject=subject, account=account, thread=n)
        luck = early if at < SPLIT - 5 * DAY else late
        answered = luck.random() < (0.9 if friend and question else 0.05)
        if answered and keep(n + 1, at + 6 * DAY):
            fake.add(n + 1, at + 6 * DAY, sent=True, refs=(n,), account=account)
    fake.db.close()
    return path


@pytest.fixture(scope="module")
def mail(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _mail(tmp_path_factory.mktemp("mail") / "index")


@pytest.fixture
def files(tmp_path: Path) -> history.Files:
    directory = tmp_path / "email"
    directory.mkdir()
    found = history.Files(directory)
    found.accounts.write_text(f"{LISTED}\n{OTHER}\n")
    return found


def test_the_run_answers_all_three_bars(files: history.Files, mail: Path) -> None:
    history.tune(files, mail, now=NOW)
    public = history.test(files, mail)
    assert public["NFR-001"]["passed"] is True
    assert set(public) == {"NFR-001", "NFR-002", "NFR-003", "settings"}
    assert public["NFR-003"]["worse_percent"]["without_sender"] > 2
    details = json.loads(files.result.read_text())
    assert details["public"] == {k: v for k, v in public.items() if k != "settings"}
    assert details["same_first_part_as_tune"] is True
    assert set(details["by_account"]) == {"A", "B"}
    assert set(details["by_year"]) == {"2017", "2018"}


def test_tuning_does_not_depend_on_what_came_after(files: history.Files, tmp_path: Path) -> None:
    seen = []
    for seed in (1, 2, 3):
        history.tune(files, _mail(tmp_path / f"index{seed}", late_seed=seed), now=NOW)
        seen.append(json.loads(files.settings.read_text()))
    assert seen[0] == seen[1] == seen[2]


def test_the_test_runs_once(files: history.Files, mail: Path) -> None:
    history.tune(files, mail, now=NOW)
    history.test(files, mail)
    with pytest.raises(history.Refused):
        history.test(files, mail)
    with pytest.raises(history.Refused):
        history.tune(files, mail, now=NOW)


def test_a_crash_while_scoring_counts_as_the_run(
    files: history.Files, mail: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    history.tune(files, mail, now=NOW)

    def crash(*_: object, **__: object) -> None:
        assert files.started.exists()
        raise RuntimeError

    with monkeypatch.context() as patch:
        patch.setattr(history.ev, "evaluate", crash)
        with pytest.raises(RuntimeError):
            history.test(files, mail)
    with pytest.raises(history.Refused):
        history.test(files, mail)


def test_a_stray_old_date_changes_no_choice(
    files: history.Files, mail: Path, tmp_path: Path
) -> None:
    chosen = []
    for source in (mail, _mail(tmp_path / "index", stray=True)):
        history.tune(files, source, now=NOW)
        chosen.append(json.loads(files.settings.read_text())["settings"])
    assert chosen[0] == chosen[1]


def test_tuning_refuses_too_little_mail(files: history.Files, tmp_path: Path) -> None:
    with pytest.raises(history.Refused, match="too little"):
        history.tune(files, _mail(tmp_path / "index", days=200), now=NOW)
    assert not files.settings.exists()


@pytest.mark.parametrize(
    "keep",
    [
        pytest.param(lambda n, at: at <= START + 200 * DAY, id="later mail is gone"),
        pytest.param(lambda n, at: n % 100 != 10, id="2% is gone"),
        pytest.param(lambda n, at: n % 2 == 0 or at <= SPLIT, id="no later replies"),
    ],
)
def test_an_incomplete_index_does_not_use_up_the_run(
    files: history.Files, mail: Path, tmp_path: Path, keep: Callable[[int, int], bool]
) -> None:
    history.tune(files, mail, now=NOW)
    with pytest.raises(history.Refused, match="the mail changed"):
        history.test(files, _mail(tmp_path / "index", keep=keep))
    assert not files.started.exists()


def test_a_fault_in_a_slice_does_not_cost_the_answer(
    files: history.Files, mail: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    history.tune(files, mail, now=NOW)

    def fail(*_: object) -> None:
        raise KeyError("hidden")

    monkeypatch.setattr(history, "_slices", fail)
    public = history.test(files, mail)
    details = json.loads(files.result.read_text())
    assert details["public"]["NFR-001"] == public["NFR-001"]
    assert details["slices_failed"] == "KeyError"


def test_figures_that_would_give_away_the_reply_rate_are_withheld() -> None:
    def met(coverage: float) -> ThresholdMetrics:
        return ThresholdMetrics("replied", 0.1, 0.123, 0.987, 1, 1, 1, coverage)

    assert history._rounded(met(0.2)) == {"precision": 0.12, "recall": 0.99}
    assert history._rounded(met(0.5)) == {"withheld": True}
    assert history._rounded(met(0.2), flat=True) == {"withheld": True}


@pytest.mark.parametrize("change", ["code", "accounts", "no settings", "old result"])
def test_the_test_refuses_other_conditions_and_is_not_used_up(
    files: history.Files, mail: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    history.tune(files, mail, now=NOW)
    if change == "code":
        monkeypatch.setattr(history, "_code", lambda: "other")
    elif change == "accounts":
        files.accounts.write_text(f"{LISTED}\n")
    elif change == "old result":
        files.result.write_text("{}")
    else:
        files.settings.unlink()
    with pytest.raises(history.Refused):
        history.test(files, mail)
    assert not files.started.exists()


@pytest.mark.parametrize("listed", [None, "", "\n \n"])
def test_without_accounts_nothing_is_read(
    files: history.Files, mail: Path, monkeypatch: pytest.MonkeyPatch, listed: str | None
) -> None:
    files.accounts.unlink()
    if listed is not None:
        files.accounts.write_text(listed)
    monkeypatch.setattr(history.index, "read", lambda *_: pytest.fail("read"))
    with pytest.raises(history.Refused):
        history.tune(files, mail, now=NOW)


def test_files_are_private_and_nothing_names_the_mail(
    files: history.Files, mail: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setattr(history, "default_dir", lambda: files.directory.parent / "digest")
    monkeypatch.setattr(history.index, "default_path", lambda: mail)
    monkeypatch.setattr(history.time, "time", lambda: NOW)
    assert history.main(["tune"]) == 0
    assert history.main(["test"]) == 0
    written = [files.settings, files.started, files.result]
    assert {stat.S_IMODE(p.stat().st_mode) for p in written} == {0o600}
    printed = "".join(capsys.readouterr())
    said = printed + "".join(p.read_text() for p in written)
    for private in ("secret", "friend", "shop", "hidden", LISTED, OTHER, "|"):
        assert private not in said
    for local in ("count", "log_loss", "auc", "actual_positive", "outcomes"):
        assert local not in printed


def test_an_error_is_told_by_its_type_only(
    files: history.Files, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    def fail(*_: object, **__: object) -> None:
        raise ValueError("hidden question from friend@secret.example")

    monkeypatch.setattr(history, "default_dir", lambda: files.directory.parent / "digest")
    monkeypatch.setattr(history.index, "default_path", lambda: Path("nowhere"))
    monkeypatch.setattr(history.index, "read", fail)
    assert history.main(["tune"]) == 1
    printed = "".join(capsys.readouterr())
    assert "ValueError" in printed
    assert "hidden" not in printed
    assert "secret" not in printed
