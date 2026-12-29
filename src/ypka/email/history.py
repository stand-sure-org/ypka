"""The history run: would the learner have known which mail the owner answers? (PLAN, E3)

``tune`` sees only the first part of the time span and writes its choices to a file. ``test`` scores
the rest with those choices, once: it leaves a mark before it starts and refuses if there is one.

``test`` prints only what may be published (D14, NFR-010); ``tune`` adds a rough
shape of the data, for this Mac only. Every other figure stays in an owner-only file.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import sys
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import ypka.learn
from ypka.digest.store import default_dir, private_dir
from ypka.email import index, labels
from ypka.email.features import Builder, load_key
from ypka.learn import eval as ev
from ypka.learn.types import Example

ACTIONS = (labels.REPLIED, labels.UNANSWERED)
FIRST_PART = 0.30
SENDER = frozenset({"sender", "domain"})
OTHERS = frozenset({"subject", "bulk", "thread", "time"})
"""List marks are here, not with the sender (NFR-003)."""
VARIANTS = {"full": frozenset[str](), "without_sender": SENDER, "without_others": OTHERS}
MIN_LOSS_FROM_REMOVAL = 0.02

# The history spans years, so slower forgetting than the learner's defaults is offered to all three.
HALF_LIVES = (*(days * labels.DAY for days in (14.0, 30.0, 90.0, 180.0, 365.0)), None)
GRIDS: dict[str, Any] = {
    "grid": [
        ev.LearnerConfig(half_life=h, group_prior=p, temperature=t)
        for h in HALF_LIVES
        for p in (1.0, 2.0, 5.0)
        for t in (1.0, 1.5, 2.0, 3.0, 4.0, 6.0)
    ],
    "overall_grid": [
        ev.OverallConfig(half_life=h, class_prior=p)
        for h in HALF_LIVES
        for p in (0.5, 1.0, 2.0, 5.0)
    ],
    "key_grid": [
        ev.KeyConfig(half_life=h, key_prior=p) for h in HALF_LIVES for p in (1.0, 2.0, 5.0, 10.0)
    ],
}


class Refused(Exception):
    """The run may not go on. The message never holds anything from the mail."""


@dataclass(frozen=True, slots=True)
class Files:
    directory: Path

    @property
    def accounts(self) -> Path:
        """The allowlist, one account per line (D6)."""
        return self.directory / "accounts"

    @property
    def settings(self) -> Path:
        return self.directory / "history-settings.json"

    @property
    def started(self) -> Path:
        return self.directory / "history-started.json"

    @property
    def result(self) -> Path:
        return self.directory / "history-result.json"


def tune(files: Files, mail_index: Path, *, now: int) -> dict[str, Any]:
    """Choose every setting on the first part. May be repeated until ``test`` has started."""
    private_dir(files.directory)
    if files.started.exists():
        raise Refused("the test has started, so its settings are final")
    accounts = _accounts(files)
    examples = _examples(files, mail_index, accounts, now)
    if len(examples) < 2:
        raise Refused("there are too few examples")
    first, last = examples[0].arrived, examples[-1].arrived
    split_at = first + FIRST_PART * (last - first)
    early = [e for e in examples if e.arrived < split_at]
    chosen = {
        name: ev.tune(
            ev.ablate_groups(early, drop),
            ACTIONS,
            key_group="sender",
            split_at=split_at,
            positive_action=labels.REPLIED,
            **GRIDS,
        ).to_dict()
        for name, drop in VARIANTS.items()
    }
    document = {
        "now": now,
        "code": _code(),
        "accounts": _digest("\n".join(accounts).encode()),
        "settings": chosen,
    }
    _write(files.settings, document, replace=True)
    return {
        "share_of_mail_in_first_part": round(len(early) / len(examples), 1),
        "years_in_span": round((last - first) / (365.25 * labels.DAY)),
        "threshold_met_bar_when_tuning": chosen["full"]["tune_threshold"]["met_bar"],
    }


def test(files: Files, mail_index: Path) -> dict[str, Any]:
    """Score the rest of the span. Once."""
    if files.started.exists():
        raise Refused("the test was started before; running it again is a decision to write down")
    if not files.settings.exists():
        raise Refused("there are no settings; run tune first")
    raw = files.settings.read_bytes()
    document = json.loads(raw)
    accounts = _accounts(files)
    if document["code"] != _code():
        raise Refused("the code changed after tune; run tune again")
    if document["accounts"] != _digest("\n".join(accounts).encode()):
        raise Refused("the accounts changed after tune; run tune again")
    settings = {name: ev.Settings.from_dict(document["settings"][name]) for name in VARIANTS}
    examples = _examples(files, mail_index, accounts, document["now"])

    split_at = settings["full"].split_at
    mark = {"code": document["code"], "settings": _digest(raw), "split_at": split_at}
    try:
        _write(files.started, mark, replace=False)
    except FileExistsError:
        raise Refused("another run has just started the test") from None

    reports = {
        name: ev.evaluate(ev.ablate_groups(examples, drop), settings[name])
        for name, drop in VARIANTS.items()
    }
    public = _public(reports)
    details = {
        "public": public,
        "scores": {name: _scores(report) for name, report in reports.items()},
        "by_account": _slices(reports["full"], 0),
        "by_year": _slices(reports["full"], 1),
    }
    _write(files.result, details, replace=False)
    return public


def _examples(files: Files, mail_index: Path, accounts: Sequence[str], now: int) -> list[Example]:
    """Oldest first. An entity is ``account|year|id``, with accounts named A, B and so on."""
    names = {account: chr(ord("A") + i) for i, account in enumerate(accounts)}
    mail = index.read(mail_index, accounts)
    builder = Builder(mail, load_key(files.directory))
    examples = [
        Example(
            entity=f"{names[m.account]}|{datetime.fromtimestamp(m.at, UTC).year}|{m.message_id}",
            groups=builder.groups(m),
            arrived=m.at,
            outcome=found.outcome,
            known_at=found.known_at,
        )
        for found in labels.replies(mail, now=now)
        for m in (found.message,)
    ]
    return sorted(examples, key=lambda e: (e.arrived, e.entity))


def _public(reports: dict[str, ev.BarReport]) -> dict[str, Any]:
    full = reports["full"]
    gain = full.vs_better_baseline
    worse = {
        name: ev.group_ablation_delta(full.model, reports[name].model)
        for name in VARIANTS
        if name != "full"
    }
    met = full.tune_threshold is not None and full.tune_threshold.met_bar
    return {
        "NFR-001": {
            "passed": full.passes_log_loss_bar,
            "better_baseline": full.better_baseline,
            "improvement_percent": _percent(gain.estimate),
            "interval_percent": [_percent(gain.low), _percent(gain.high)],
        },
        "NFR-002": {
            "passed": full.passes_threshold_bar,
            "threshold_met_bar_when_tuning": met,
            "learner": _rounded(full.test_threshold),
            "better_baseline": _rounded(full.better_baseline_test_threshold),
        },
        "NFR-003": {
            "passed": all(change >= MIN_LOSS_FROM_REMOVAL for change in worse.values()),
            "worse_percent": {name: _percent(change) for name, change in worse.items()},
        },
    }


def _percent(share: float) -> float:
    return round(100 * share, 1)


def _rounded(found: ev.ThresholdMetrics | None) -> dict[str, float] | None:
    if found is None:
        return None
    return {"precision": round(found.precision, 2), "recall": round(found.recall, 2)}


def _scores(report: ev.BarReport) -> dict[str, Any]:
    """Figures only: a report also holds every prediction with its message's id."""
    return {
        "log_loss": report.model.mean_log_loss,
        "log_loss_overall": report.overall_baseline.mean_log_loss,
        "log_loss_sender": report.key_baseline.mean_log_loss,
        "brier": report.model.mean_brier,
        "pr_auc": report.model_pr_auc,
        "pr_auc_overall": report.overall_pr_auc,
        "pr_auc_sender": report.key_pr_auc,
        "outcomes": dict(report.model.per_action_counts),
        "versus_better_baseline": asdict(report.vs_better_baseline),
    }


def _slices(report: ev.BarReport, part: int) -> dict[str, Any]:
    found = ev.slice_report(report, lambda entity: entity.split("|")[part])
    return {name: asdict(piece) for name, piece in found.items()}


def _accounts(files: Files) -> list[str]:
    if not files.accounts.exists():
        raise Refused("no accounts are listed, so nothing is read")
    listed = sorted({line.strip() for line in files.accounts.read_text().splitlines()} - {""})
    if not listed:
        raise Refused("no accounts are listed, so nothing is read")
    return listed


def _code() -> str:
    """One digest of the learner and the email module, so that both halves run the same code."""
    found = hashlib.sha256()
    for package in (Path(__file__).parent, Path(ypka.learn.__file__).parent):
        for source in sorted(package.glob("*.py")):
            found.update(f"{package.name}/{source.name}\0".encode() + source.read_bytes() + b"\0")
    return found.hexdigest()


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write(path: Path, document: dict[str, Any], *, replace: bool) -> None:
    text = json.dumps(_finite(document), indent=2, sort_keys=True, allow_nan=False)
    target = path.with_suffix(".new") if replace else path
    if replace:
        target.unlink(missing_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    with os.fdopen(os.open(target, flags, 0o600), "w") as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
    if replace:
        target.replace(path)


def _finite(value: Any) -> Any:
    """A slice without replies has no precision-recall area: null, not NaN."""
    if isinstance(value, dict):
        return {key: _finite(v) for key, v in value.items()}
    if isinstance(value, list | tuple):
        return [_finite(v) for v in value]
    return None if isinstance(value, float) and not math.isfinite(value) else value


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args not in (["tune"], ["test"]):
        print("usage: python -m ypka.email.history tune|test", file=sys.stderr)
        return 2
    files = Files(default_dir().parent / "email")
    try:
        if args == ["tune"]:
            found = tune(files, index.default_path(), now=int(time.time()))
        else:
            found = test(files, index.default_path())
    except Refused as exc:
        print(f"ypka: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # the type only: a message or a traceback can quote the mail (NFR-005)
        print(f"ypka: the run failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(json.dumps(found, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
