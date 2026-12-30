"""The planted examples are gemini.seesaw's, all invented; CANARY text must never be printed."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import push_checks as checks

ROOT = Path(__file__).parents[2]
SCRIPT = ROOT / "scripts" / "push_checks.py"
PLANTED = Path(__file__).parent / "planted"
CASES = json.loads((PLANTED / "02_forbidden_files" / "cases.json").read_text())
WHERE = {
    "03": "src/ypka/pace/",
    "04": "src/ypka/pace/",
    "05": "src/ypka/pace/",
    "06": "src/ypka/pace/",
    "07": "src/ypka/pace/",
    "08": ".specify/features/pace/reviews/",
}
RULES = {
    "03": {"home-path"},
    "04": {"mail-address"},
    "05": {"import", "network-tool"},
    "06": {"calendar-type"},
    "07": {"store-schema"},
    "08": {"personal-figure"},
}


def planted(kind: str) -> list[Path]:
    found = sorted(p for d in WHERE for p in PLANTED.glob(f"{d}_*/{kind}_*"))
    assert found
    return found


def rules(path: str, data: bytes) -> set[str]:
    return {p.rule for p in checks.check_file(path, data)}


@pytest.mark.parametrize("file", planted("fail"), ids=lambda p: p.name)
def test_a_planted_example_is_refused_for_its_own_rule(file: Path) -> None:
    kind = file.parent.name[:2]
    found = rules(WHERE[kind] + file.name, file.read_bytes())
    assert found
    assert found <= RULES[kind]


@pytest.mark.parametrize("file", planted("pass"), ids=lambda p: p.name)
def test_a_harmless_look_alike_passes(file: Path) -> None:
    assert rules(WHERE[file.parent.name[:2]] + file.name, file.read_bytes()) == set()


@pytest.mark.parametrize("path", CASES["must_fail_paths"])
def test_a_private_file_is_refused_anywhere(path: str) -> None:
    assert rules(path, b"x") == {"private-file"}


def test_a_renamed_database_is_refused() -> None:
    case = CASES["must_fail_magic_bytes"]
    assert rules(case["path"], case["ascii_prefix"].encode() + b"\1") == {"database-content"}


@pytest.mark.parametrize("path", CASES["must_pass_paths"])
def test_a_similar_name_passes(path: str) -> None:
    assert rules(path, b"x = 1\n") == set()


@pytest.mark.parametrize(
    ("name", "agent", "refused"),
    [
        ("fail_agent_env_signed_merge", True, True),
        ("fail_agent_env_signed_merge", False, False),  # the owner's own shell
        ("fail_ci_signed_bot_commit", False, True),
        ("pass_unsigned_bot_mentions_gpgsig_in_body", True, False),
        ("pass_human_signed_no_agent_env", False, False),
    ],
)
def test_signed_commits(name: str, agent: bool, refused: bool) -> None:
    raw = (PLANTED / "01_signed_agent_commit" / f"{name}.txt").read_bytes()
    assert bool(checks.check_commit(raw, agent=agent)) is refused


def test_githubs_own_signature_passes() -> None:
    raw = (PLANTED / "01_signed_agent_commit" / "fail_agent_env_signed_merge.txt").read_bytes()
    raw = raw.replace(
        b"committer Alex Example <alex@example.com>", b"committer GitHub <noreply@github.com>"
    )
    assert checks.check_commit(raw, agent=True) == []


@pytest.mark.parametrize(
    "code",
    [
        "import importlib\nimportlib.import_module(name)\n",
        "import Quartz\nQuartz.CGEventTapCreate()\n",
        "from ypka import digest\n",
        "from .. import email\n",
        "from subprocess import run\nrun('/usr/bin/curl x', shell=True)\n",
        "SQL = f'CREATE TABLE {name} (a)'\n",
        "SQL = 'ALTER TABLE decisions ADD COLUMN title'\n",
        "SQL = 'CREATE TABLE current_state (id INTEGER)'\n",
        "SQL = 'CREATE TABLE h1_result (id INTEGER, outcome TEXT)'\n",
        "SQL = 'CREATE TABLE h1_result (id INTEGER PRIMARY KEY CHECK (id = 1), extra INTEGER)'\n",
    ],
)
def test_other_ways_in_are_refused(code: str) -> None:
    assert rules("src/ypka/pace/x.py", code.encode())


def test_what_pace_has_today_passes() -> None:
    files = list((ROOT / ".specify/features/pace").rglob("*.md"))
    assert files
    for file in files:
        assert checks.check_file(str(file.relative_to(ROOT)), file.read_bytes()) == []


# --- with real repositories -----------------------------------------------------------------


class Repo:
    def __init__(self, path: Path, env: dict[str, str]) -> None:
        self.path, self.env = path, env

    def git(self, *args: str, ok: bool = True) -> subprocess.CompletedProcess[str]:
        done = subprocess.run(
            ["git", *args],
            cwd=self.path,
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert not ok or done.returncode == 0, done.stderr
        return done

    def commit(self, path: str, text: str | None) -> None:
        file = self.path / path
        if text is None:
            file.unlink()
        else:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "x")


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    """A clone with the hook installed and nothing of the owner's git settings."""
    env = {
        k: v for k, v in os.environ.items() if k not in checks.AGENT_VARIABLES and k[:4] != "GIT_"
    }
    env |= {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
    for who in ("AUTHOR", "COMMITTER"):
        env |= {f"GIT_{who}_NAME": "Alex", f"GIT_{who}_EMAIL": "alex@example.com"}
    (tmp_path / "work").mkdir()
    r = Repo(tmp_path / "work", env)
    r.git("init", "-q", "--bare", "-b", "main", str(tmp_path / "remote.git"))
    r.git("init", "-q", "-b", "main")
    r.git("remote", "add", "origin", str(tmp_path / "remote.git"))
    r.commit("scripts/push_checks.py", SCRIPT.read_text())
    r.git("push", "-q", "origin", "main")
    subprocess.run([sys.executable, str(SCRIPT), "install"], cwd=r.path, env=env, check=True)
    r.git("switch", "-q", "-c", "topic")
    return r


def test_text_that_a_later_commit_deletes_is_still_refused_and_not_printed(repo: Repo) -> None:
    repo.commit("src/ypka/pace/a.py", 'MAIL = "canary_person@acme-private.org"\n')
    repo.commit("src/ypka/pace/a.py", None)
    done = repo.git("push", "origin", "topic", ok=False)
    assert done.returncode != 0
    assert "mail-address src/ypka/pace/a.py:1" in done.stderr
    assert "canary" not in (done.stdout + done.stderr).lower()
    assert repo.git("ls-remote", "origin", "topic").stdout == ""


def test_a_clean_push_and_a_branch_deletion_go_through(repo: Repo) -> None:
    repo.commit("src/ypka/pace/a.py", "x = 1\n")
    repo.git("push", "origin", "topic")
    repo.git("push", "origin", "--delete", "topic")


def test_a_push_from_a_worktree_is_checked(repo: Repo, tmp_path: Path) -> None:
    repo.git("worktree", "add", "-q", "-b", "other", str(tmp_path / "tree"))
    tree = Repo(tmp_path / "tree", repo.env)
    tree.commit("notes.sqlite3", "x")
    assert "private-file" in tree.git("push", "origin", "other", ok=False).stderr


def test_a_branch_without_the_script_is_checked_with_mains(repo: Repo) -> None:
    repo.commit("scripts/push_checks.py", None)
    repo.commit("run.log", "x")
    assert "private-file run.log" in repo.git("push", "origin", "topic", ok=False).stderr


def test_what_a_merge_itself_adds_is_checked(repo: Repo) -> None:
    repo.commit("a.txt", "a")
    repo.git("switch", "-q", "-c", "side", "main")
    repo.commit("b.txt", "b")
    repo.git("merge", "-q", "--no-commit", "topic")
    (repo.path / "run.log").write_text("x")
    repo.git("add", "-A")
    repo.git("commit", "-q", "-m", "merge")
    assert "private-file run.log" in repo.git("push", "origin", "side", ok=False).stderr


def test_install_leaves_someone_elses_hook_alone(repo: Repo) -> None:
    hook = repo.path / ".git/hooks/pre-push"
    hook.write_text("#!/bin/sh\n")
    done = subprocess.run(
        [sys.executable, str(SCRIPT), "install"], cwd=repo.path, env=repo.env, check=False
    )
    assert done.returncode == 1
    assert hook.read_text() == "#!/bin/sh\n"


# --- from gemini.seesaw's review of PR 44 ---------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TABLE current_state (id INTEGER CHECK (id = 1), last_why TEXT)",
        "CREATE TABLE decisions (time REAL); INSERT INTO decisions VALUES (1)",
        "CREATE TEMP TABLE decisions (time REAL)",
        "CREATE TABLE decisions AS SELECT 1 AS time",
        "CREATE TABLE decisions (time REAL); WITH RECURSIVE a(x) AS"
        " (SELECT 1 UNION ALL SELECT x FROM a) SELECT count(*) FROM a",
    ],
)
def test_a_schema_file_only_makes_the_specs_tables(sql: str) -> None:
    assert rules("src/ypka/pace/s.sql", sql.encode()) == {"store-schema"}


@pytest.mark.parametrize(
    "code",
    [
        "import subprocess\nsubprocess.run(args=['curl', 'x'])\n",
        "class BusySpan:\n    start_ms: int\n    end_ms: int\n    title: str\n",
        "class RichSpan(BusySpan):\n    title: str = ''\n",
        "from ....email import index\n",
    ],
)
def test_more_ways_in_are_refused(code: str) -> None:
    assert rules("src/ypka/pace/x.py", code.encode())


def test_a_compiled_file_is_refused() -> None:
    """It holds the path of the folder it was compiled in."""
    assert rules("scripts/__pycache__/x.cpython-313.pyc", b"x") == {"private-file"}


def test_a_docstring_may_name_a_table() -> None:
    code = '"""Never runs CREATE TABLE minute_ticks."""\n\ndef f():\n    """ALTER TABLE x."""\n'
    assert rules("src/ypka/pace/store.py", code.encode()) == set()


@pytest.mark.skipif(not os.access("/usr/bin/python3", os.X_OK), reason="no system Python")
def test_the_systems_older_python_accepts_the_specs_schema() -> None:
    schema = PLANTED / "07_store_schema" / "pass_spec_store_schema.sql"
    code = (
        "import sys, pathlib; sys.path.insert(0, sys.argv[1]); import push_checks as c;"
        "print(c.check_schema('x', pathlib.Path(sys.argv[2]).read_text(), 1))"
    )
    done = subprocess.run(
        ["/usr/bin/python3", "-B", "-c", code, str(SCRIPT.parent), str(schema)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert done.stdout.strip() == "[]"


def test_a_commit_that_only_another_remote_has_is_checked(repo: Repo, tmp_path: Path) -> None:
    repo.git("init", "-q", "--bare", str(tmp_path / "backup.git"))
    repo.git("remote", "add", "backup", str(tmp_path / "backup.git"))
    repo.commit("run.log", "x")
    repo.git("push", "-q", "--no-verify", "backup", "topic")
    assert "private-file run.log" in repo.git("push", "origin", "topic", ok=False).stderr


def test_a_push_to_the_remotes_url_counts_as_that_remote(repo: Repo, tmp_path: Path) -> None:
    repo.commit("old.log", "x")
    repo.git("push", "-q", "--no-verify", "origin", "topic")
    repo.git("push", str(tmp_path / "remote.git"), "topic:another")


# --- notes from the last reviews of PR 44 ---------------------------------------------------


def test_a_relative_import_inside_pace_passes() -> None:
    assert (
        rules("src/ypka/pace/sub/x.py", b"from ...pace import z\nfrom ..rules import y\n") == set()
    )


@pytest.mark.parametrize("code", ["from ... import email\n", "from ...email import index\n"])
def test_a_relative_import_out_of_a_nested_module_is_refused(code: str) -> None:
    assert rules("src/ypka/pace/sub/x.py", code.encode()) == {"import"}


@pytest.mark.parametrize(
    ("url", "same"),
    [
        ("https://github.com/org/ypka", True),
        ("ssh://git@github.com/org/ypka.git", True),
        ("git@github.com:org/ypka.git", True),
        ("git@gitea.example:org/ypka.git", False),
        ("https://github.com/other/ypka", False),
    ],
)
def test_a_url_counts_as_a_remote_only_on_the_same_host(
    monkeypatch: pytest.MonkeyPatch, url: str, same: bool
) -> None:
    answers = {"remote": b"origin\n", "remote get-url origin": b"git@github.com:org/ypka.git\n"}
    monkeypatch.setattr(checks, "git", lambda *args: answers[" ".join(args)])
    assert checks.known_refs(url) == (["--remotes=origin"] if same else [])
