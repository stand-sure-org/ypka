"""The history run: would the learner have known which mail the owner answers? (PLAN, E3)

``tune`` sees only the first part of the time span and writes its choices to a file. ``test`` scores
the rest with those choices, once: it leaves a mark before it starts and refuses if there is one.

``test`` prints only what may be published (D14, NFR-010); ``tune`` adds a rough
shape of the data, for this Mac only. Every other figure stays in an owner-only file.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import sys
import tempfile
import time
from collections import Counter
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

# Fixed before anyone looked at the data (SPEC, "How the bar is computed").
WEEK = 7 * labels.DAY
BUSY_WEEKS = 4
BUSY = 5
"""The span starts at the first of BUSY_WEEKS weeks in a row with BUSY examples each, so that a few
stray old dates cannot stretch it."""
MIN_WEEKS = 12
MIN_PER_OUTCOME = 30
"""The least that tuning may be judged on."""
TOLERANCE = 0.01
"""How far the number of examples may move between ``tune`` and ``test``."""
MOST_COVERAGE = 0.5
"""Above this, precision and recall together would nearly give away how often the owner replies."""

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


@dataclass(frozen=True, slots=True)
class Found:
    examples: list[Example]
    undated: int
    """Left out: marked as answered, but nobody knows when. The mark may be younger than the split,
    so this one choice can depend on a later fact. The index cannot tell."""


def tune(files: Files, mail_index: Path, *, now: int) -> dict[str, Any]:
    """Choose every setting on the first part. May be repeated until ``test`` has started."""
    private_dir(files.directory)
    if files.started.exists():
        raise Refused("the test has started, so its settings are final")
    accounts = _accounts(files)
    key = load_key(files.directory)
    found = _examples(mail_index, accounts, key, now)
    start = _start(found.examples)
    examples = [e for e in found.examples if e.arrived >= start]
    split_at = _split(examples)
    early = [e for e in examples if e.arrived < split_at]
    _enough(early, split_at)
    settings = _choose(early, split_at)
    _rehearse(early, split_at)
    document = {
        "now": now,
        "start": start,
        "code": _code(),
        "accounts": _keyed(key, accounts),
        "mail": _shape(examples, split_at, key),
        "undated": found.undated,
        "settings": {name: chosen.to_dict() for name, chosen in settings.items()},
    }
    _write(files.settings, document, replace=True)
    threshold = settings["full"].tune_threshold
    return {
        "rehearsal": "ok",
        "settings": _digest(files.settings.read_bytes()),
        "share_of_mail_in_first_part": round(len(early) / len(examples), 1),
        "years_in_span": round((examples[-1].arrived - start) / (365.25 * labels.DAY)),
        "threshold_met_bar_when_tuning": threshold is not None and threshold.met_bar,
    }


def test(files: Files, mail_index: Path) -> dict[str, Any]:
    """Score the rest of the span. Once. Whatever can be checked is checked before the mark."""
    private_dir(files.directory)
    if files.started.exists():
        raise Refused("the test was started before; running it again is a decision to write down")
    if files.result.exists():
        raise Refused("there is a result already")
    if not files.settings.exists():
        raise Refused("there are no settings; run tune first")
    raw = files.settings.read_bytes()
    document = json.loads(raw)
    accounts = _accounts(files)
    key = load_key(files.directory)
    if document["code"] != _code():
        raise Refused("the code changed after tune; run tune again")
    if document["accounts"] != _keyed(key, accounts):
        raise Refused("the accounts changed after tune; run tune again")
    settings = {name: ev.Settings.from_dict(document["settings"][name]) for name in VARIANTS}
    split_at = settings["full"].split_at
    found = _examples(mail_index, accounts, key, document["now"])
    examples = [e for e in found.examples if e.arrived >= document["start"]]
    shape = _shape(examples, split_at, key)
    late = {e.outcome for e in examples if e.arrived >= split_at}
    # One message for all: which of them it was would be a look at the rest of the span.
    if late != set(ACTIONS) or not _close(document["mail"], shape):
        raise Refused("the mail changed after tune; run tune again")

    mark = {"code": document["code"], "settings": _digest(raw), "split_at": split_at}
    try:
        _write(files.started, mark, replace=False)
    except FileExistsError:
        raise Refused("another run has just started the test") from None

    public = _score(examples, settings, files.result, same_first_part=document["mail"] == shape)
    return {**public, "settings": mark["settings"]}


def _score(
    examples: Sequence[Example],
    settings: dict[str, ev.Settings],
    path: Path,
    *,
    same_first_part: bool,
) -> dict[str, Any]:
    reports = {
        name: ev.evaluate(ev.ablate_groups(examples, drop), settings[name])
        for name, drop in VARIANTS.items()
    }
    public: dict[str, Any] = _finite(_public(reports))
    details = {
        "public": public,
        "scores": {name: _scores(report) for name, report in reports.items()},
        "same_first_part_as_tune": same_first_part,
    }
    _write(path, details, replace=False)  # the answer is safe before anything else can fail
    try:
        details["by_account"] = _slices(reports["full"], 0)
        details["by_year"] = _slices(reports["full"], 1)
    except Exception as exc:
        details["slices_failed"] = type(exc).__name__
    _write(path, details, replace=True)
    return public


def _choose(early: Sequence[Example], split_at: float) -> dict[str, ev.Settings]:
    return {
        name: ev.tune(
            ev.ablate_groups(early, drop),
            ACTIONS,
            key_group="sender",
            split_at=split_at,
            positive_action=labels.REPLIED,
            **GRIDS,
        )
        for name, drop in VARIANTS.items()
    }


def _rehearse(early: Sequence[Example], split_at: float) -> None:
    """Run all of ``test``'s scoring on the first part alone, and say nothing of what it found."""
    known = [e for e in early if e.known_at is not None and e.known_at <= split_at]
    split = _split(known)
    settings = _choose([e for e in known if e.arrived < split], split)
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "rehearsal.json"
        _score(known, settings, path, same_first_part=True)
        if "slices_failed" in json.loads(path.read_text()):
            raise Refused("the rehearsal failed on the slices")


def _start(examples: Sequence[Example]) -> float:
    if examples:
        first = examples[0].arrived
        weeks = Counter(int((e.arrived - first) // WEEK) for e in examples)
        for week in sorted(weeks):
            if all(weeks[week + i] >= BUSY for i in range(BUSY_WEEKS)):
                return next(e.arrived for e in examples if e.arrived >= first + week * WEEK)
    raise Refused("there is too little mail")


def _split(examples: Sequence[Example]) -> float:
    first, last = examples[0].arrived, examples[-1].arrived
    return first + FIRST_PART * (last - first)


def _enough(early: Sequence[Example], split_at: float) -> None:
    """Tuning is judged on mail two horizons after the start and one before the split."""
    first = early[0].arrived if early else split_at
    judged = [
        e for e in early if first + 2 * labels.HORIZON <= e.arrived < split_at - labels.HORIZON
    ]
    weeks = {e.arrived // WEEK for e in judged}
    outcomes = Counter(e.outcome for e in judged)
    if len(weeks) < MIN_WEEKS or any(outcomes[action] < MIN_PER_OUTCOME for action in ACTIONS):
        raise Refused("there is too little mail to tune on")


def _shape(examples: Sequence[Example], split_at: float, key: bytes) -> dict[str, Any]:
    """Counts of all examples and of the first part, and a digest of what the first part knew."""
    early = [e for e in examples if e.arrived < split_at]
    known = [
        (e.entity, e.arrived, *((e.outcome, e.known_at) if (e.known_at or 0) <= split_at else ()))
        for e in early
    ]
    return {
        "examples": len(examples),
        "first_part": len(early),
        "digest": _keyed(key, [json.dumps(known)]),
    }


def _close(then: dict[str, Any], now: dict[str, Any]) -> bool:
    return all(
        abs(now[name] - then[name]) <= TOLERANCE * then[name] for name in ("examples", "first_part")
    )


def _examples(mail_index: Path, accounts: Sequence[str], key: bytes, now: int) -> Found:
    """Oldest first. An entity is ``account|year|id``, with accounts named A, B and so on."""
    names = {account: chr(ord("A") + i) for i, account in enumerate(accounts)}
    mail = index.read(mail_index, accounts)
    builder = Builder(mail, key)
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
    settled = sum(not m.sent and now - m.at >= labels.SETTLED for m in mail)
    examples.sort(key=lambda e: (e.arrived, e.entity))
    return Found(examples, undated=settled - len(examples))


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
            "better_baseline": _rounded(
                full.better_baseline_test_threshold, flat=full.better_baseline == "overall"
            ),
        },
        "NFR-003": {
            "passed": all(change >= MIN_LOSS_FROM_REMOVAL for change in worse.values()),
            "worse_percent": {name: _percent(change) for name, change in worse.items()},
        },
    }


def _percent(share: float) -> float:
    return round(100 * share, 1)


def _rounded(found: ev.ThresholdMetrics | None, *, flat: bool = False) -> dict[str, Any] | None:
    """A rule that says "reply" to nearly everything has the reply rate as its precision, and the
    overall rate can do nothing else. Such figures stay on this Mac (NFR-010)."""
    if found is None:
        return None
    if flat or found.coverage >= MOST_COVERAGE:
        return {"withheld": True}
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
        "threshold": _known(report.test_threshold),
        "threshold_better_baseline": _known(report.better_baseline_test_threshold),
        "outcomes": dict(report.model.per_action_counts),
        "versus_better_baseline": asdict(report.vs_better_baseline),
    }


def _known(found: ev.ThresholdMetrics | None) -> dict[str, Any] | None:
    return None if found is None else asdict(found)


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
    """One digest of Python, the learner and the email module: both halves run the same code."""
    found = hashlib.sha256(sys.version.encode())
    for package in (Path(__file__).parent, Path(ypka.learn.__file__).parent):
        for source in sorted(package.glob("*.py")):
            found.update(f"{package.name}/{source.name}\0".encode() + source.read_bytes() + b"\0")
    return found.hexdigest()


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _keyed(key: bytes, values: Sequence[str]) -> str:
    return hmac.new(key, "\n".join(values).encode(), hashlib.sha256).hexdigest()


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
    print(json.dumps(_finite(found), indent=2, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
