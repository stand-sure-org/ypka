"""Tests for the E8 group Shapley email attribution script on invented mail only."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from tests.email.fakes import LISTED, OTHER
from tests.email.test_history import NOW, _mail
from ypka.email import attribution, history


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


def test_attribution_refuses_before_history_test_has_run(files: history.Files, mail: Path) -> None:
    with pytest.raises(history.Refused, match="no settings"):
        attribution.run(files, mail)
    history.tune(files, mail, now=NOW)
    with pytest.raises(history.Refused, match="not run yet"):
        attribution.run(files, mail)


def test_attribution_explains_frozen_run_without_changing_e3_files(
    files: history.Files, mail: Path
) -> None:
    history.tune(files, mail, now=NOW)
    history.test(files, mail)
    settings_before = files.settings.read_bytes()
    started_before = files.started.read_bytes()
    result_before = files.result.read_bytes()

    public = attribution.run(files, mail)

    assert files.settings.read_bytes() == settings_before
    assert files.started.read_bytes() == started_before
    assert files.result.read_bytes() == result_before

    groups = {"sender", "domain", "subject", "bulk", "thread", "time"}
    assert public["scope"] == "whole_70_percent_history_period_not_today"
    assert set(public["loss_shapley_share_percent"]) == groups
    assert set(public["leave_one_out_worsening_percent"]) == groups
    assert set(public["solo_reduction_percent"]) == groups
    assert sum(public["loss_shapley_share_percent"].values()) == pytest.approx(100.0, abs=0.5)
    assert sum(public["mean_abs_contribution_share_percent"].values()) == pytest.approx(
        100.0, abs=0.5
    )

    # On invented mail where friend (sender/domain) and question (subject) drive replies,
    # sender+domain and subject dominate loss Shapley shares.
    shares = public["loss_shapley_share_percent"]
    assert shares["sender"] + shares["domain"] > 20.0
    assert shares["subject"] > 20.0

    # Local 0600 file holds full unrounded figures; public dict matches.
    local_path = files.directory / attribution.RESULT_FILE
    assert stat.S_IMODE(local_path.stat().st_mode) == 0o600
    details = json.loads(local_path.read_text())
    assert details["public"] == public
    assert details["same_first_part_as_tune"] is True
    assert details["scored_count"] > 0
    assert sum(details["loss_shapley"].values()) == pytest.approx(
        details["total_reduction"], abs=1e-12
    )


def test_stdout_contains_zero_mail_counts_or_absolute_losses(
    files: history.Files,
    mail: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    history.tune(files, mail, now=NOW)
    history.test(files, mail)
    monkeypatch.setattr(attribution, "default_dir", lambda: files.directory.parent / "digest")
    monkeypatch.setattr(attribution.index, "default_path", lambda: mail)

    assert attribution.main([]) == 0
    printed = capsys.readouterr().out
    local_text = (files.directory / attribution.RESULT_FILE).read_text()

    for private in ("secret", "friend", "shop", "hidden", LISTED, OTHER, "|"):
        assert private not in printed + local_text
    for local_only in (
        "scored_count",
        "compared",
        "empty_log_loss",
        "full_log_loss",
        "total_reduction",
        "by_account",
        "by_year",
    ):
        assert local_only not in printed


def test_main_errors_print_type_only(
    files: history.Files,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail(*_: object, **__: object) -> None:
        raise ValueError("hidden question from friend@secret.example")

    monkeypatch.setattr(attribution, "default_dir", lambda: files.directory.parent / "digest")
    monkeypatch.setattr(attribution.index, "default_path", lambda: Path("nowhere"))
    monkeypatch.setattr(attribution, "run", fail)

    assert attribution.main([]) == 1
    err = capsys.readouterr().err
    assert "ValueError" in err
    assert "hidden" not in err
    assert "secret" not in err
