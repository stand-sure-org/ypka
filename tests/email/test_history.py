"""The history run on invented mail: it peeks at nothing, runs once, and says little."""

from __future__ import annotations

import json
import random
import stat
from pathlib import Path

import pytest

from tests.email.fakes import DAY, LISTED, OTHER, FakeIndex
from ypka.email import history

START = 1_500_000_000
SPAN = 400
NOW = START + (SPAN + 31) * DAY
SPLIT = START + int(0.3 * (SPAN - 1) * DAY)


def _mail(path: Path, *, late_seed: int = 1) -> Path:
    """Two messages a day. Friends asking a question are answered, six days later. ``late_seed``
    changes only what nobody could know at the split: later mail, and later answers."""
    fake = FakeIndex(path)
    early, late = random.Random(1), random.Random(late_seed)  # noqa: S311 - invented mail
    for i in range(2 * SPAN - 1):
        at = START + i * DAY // 2
        chance = early if at < SPLIT else late
        friend, question = chance.random() < 0.4, chance.random() < 0.4
        sender = f"{'friend' if friend else 'shop'}{chance.randrange(6)}@secret.example"
        account = OTHER if i % 5 == 0 else LISTED
        subject = "hidden question" if question else "hidden notice"
        fake.add(10 + 2 * i, at, sender=sender, subject=subject, account=account, thread=10 + 2 * i)
        luck = early if at < SPLIT - 5 * DAY else late
        if luck.random() < (0.9 if friend and question else 0.05):
            fake.add(11 + 2 * i, at + 6 * DAY, sent=True, refs=(10 + 2 * i,), account=account)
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
    assert set(public) == {"NFR-001", "NFR-002", "NFR-003"}
    assert public["NFR-003"]["worse_percent"]["without_sender"] > 2
    details = json.loads(files.result.read_text())
    assert details["public"] == public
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


@pytest.mark.parametrize("change", ["code", "accounts", "no settings"])
def test_the_test_refuses_other_conditions_and_is_not_used_up(
    files: history.Files, mail: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    history.tune(files, mail, now=NOW)
    if change == "code":
        monkeypatch.setattr(history, "_code", lambda: "other")
    elif change == "accounts":
        files.accounts.write_text(f"{LISTED}\n")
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
