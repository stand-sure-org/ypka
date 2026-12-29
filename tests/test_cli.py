from collections import Counter

import pytest

from tests.digest.fakes import FakeModel
from ypka import cli
from ypka.digest.daily import BUSY
from ypka.digest.model import ModelDown
from ypka.digest.store import Store, locked


@pytest.fixture(autouse=True)
def directory(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "default_dir", lambda: tmp_path / "d")
    monkeypatch.delenv("SEESAW_NATS_URL", raising=False)
    monkeypatch.setenv("SEESAW_NATS_CONSUMER_PASSWORD", "test")
    return tmp_path / "d"


def test_status_counts_and_shows_no_text(directory, capsys):
    assert cli.main(["digest", "status"]) == 0
    assert not directory.exists()
    store = Store(directory)
    payload = {"window": {"title": "private title"}, "content": {"text": "private words here"}}
    store.save({"id": "01A", "ts_ms": 1, "app": "Chrome"}, payload)
    store.close()
    assert cli.main(["digest", "status"]) == 0
    out = capsys.readouterr().out
    assert "1 events, 1 groups" in out
    assert "private" not in out


def test_collect_needs_a_password(monkeypatch):
    monkeypatch.delenv("SEESAW_NATS_CONSUMER_PASSWORD")
    assert cli.main(["digest", "collect"]) == 2


def test_collect_refuses_another_machine(monkeypatch):
    monkeypatch.setenv("SEESAW_NATS_URL", "nats://nats.example.com")
    assert cli.main(["digest", "collect"]) == 2


def test_collect_refuses_a_second_run(directory):
    with locked(directory):
        assert cli.main(["digest", "collect"]) == BUSY


def test_collect_gives_up_soon_when_nats_is_down(monkeypatch, capsys):
    monkeypatch.setattr(cli.seesaw, "CONNECT_S", 0.3)
    monkeypatch.setenv("SEESAW_NATS_URL", "nats://127.0.0.1:1")
    assert cli.main(["digest", "collect"]) == 1
    assert "127.0.0.1" not in capsys.readouterr().err


# page ------------------------------------------------------------------------------------------


@pytest.fixture
def ready(directory, monkeypatch):
    """A config, one saved event, and models that answer."""
    store = Store(directory)
    payload = {"window": {"title": "private title"}, "content": {"text": "private words here"}}
    store.save({"id": "01A", "ts_ms": 1, "app": "Chrome"}, payload)
    store.close()
    (directory / "config.toml").write_text('projects = ["alpha"]\n')
    monkeypatch.setattr(cli, "Ollama", lambda url, name: Verified())


class Verified(FakeModel):
    def verify(self):
        pass


def saved(directory):
    store = Store(directory)
    try:
        return len(store.events())
    finally:
        store.close()


def test_page_needs_no_password_and_prints_no_text(ready, directory, monkeypatch, capsys):
    monkeypatch.delenv("SEESAW_NATS_CONSUMER_PASSWORD")
    assert cli.main(["digest", "page"]) == 0
    [page] = (directory / "pages").glob("*.html")
    out = capsys.readouterr()
    assert str(page) in out.out
    assert "1 done" in out.out
    assert "private title" not in out.out + out.err
    assert "private words" not in out.out + out.err
    assert "parser" not in out.out + out.err
    assert saved(directory) == 0


def test_page_without_a_config_says_what_to_write(directory, capsys):
    assert cli.main(["digest", "page"]) == 2
    assert "config.toml" in capsys.readouterr().err


def test_page_with_nothing_saved(ready, directory, capsys):
    assert cli.main(["digest", "page"]) == 0
    assert cli.main(["digest", "page"]) == 0
    assert "nothing saved" in capsys.readouterr().out


def test_page_when_the_model_is_down(ready, directory, monkeypatch, capsys):
    model = Verified(notes=ModelDown("Ollama is not answering"))
    monkeypatch.setattr(cli, "Ollama", lambda url, name: model)
    assert cli.main(["digest", "page"]) == 1
    assert "not answering" in capsys.readouterr().err
    assert saved(directory) == 1


def test_page_refuses_a_model_elsewhere(directory, ready, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(cli, "default_dir", lambda: directory)
    (directory / "config.toml").write_text('projects = ["a"]\nollama = "http://x.test"\n')
    assert cli.main(["digest", "page"]) == 2
    assert saved(directory) == 1


def test_page_refuses_a_second_run(ready, directory):
    with locked(directory):
        assert cli.main(["digest", "page"]) == BUSY


def test_digest_alone_collects_and_writes_the_page(ready, directory, monkeypatch, capsys):
    async def collect(*args):
        return Counter({"saved": 2, "lost": 3}), 4

    monkeypatch.setattr(cli, "_collect", collect)
    assert cli.main(["digest"]) == 1  # something was lost, but the page is there
    [page] = (directory / "pages").glob("*.html")
    assert "3 memo(s) could not be saved" in page.read_text()
    assert "4 event(s)" in page.read_text()


def test_digest_alone_collects_even_if_the_model_is_down(ready, directory, monkeypatch, capsys):
    async def collect(*args):
        return Counter({"saved": 2}), 0

    def verify(self):
        raise ModelDown("Ollama is not answering")

    monkeypatch.setattr(cli, "_collect", collect)
    monkeypatch.setattr(Verified, "verify", verify)
    assert cli.main(["digest"]) == 1  # SeeSaw's copy expires in a day, so the memos come first
    out = capsys.readouterr()
    assert "2 saved" in out.out
    assert "not answering" in out.err
    assert saved(directory) == 1


def test_digest_alone_stops_if_it_cannot_collect(ready, directory, monkeypatch):
    monkeypatch.setattr(cli.seesaw, "CONNECT_S", 0.3)
    monkeypatch.setenv("SEESAW_NATS_URL", "nats://127.0.0.1:1")
    assert cli.main(["digest"]) == 1
    assert not (directory / "pages").exists()


def test_what_a_collect_lost_is_on_the_next_page_and_only_there(
    ready, directory, monkeypatch, capsys
):
    async def collect(*args):
        return Counter({"lost": 3}), 4

    monkeypatch.setattr(cli, "_collect", collect)
    assert cli.main(["digest", "collect"]) == 1
    assert cli.main(["digest", "page"]) == 0
    [page] = (directory / "pages").glob("*.html")
    assert "3 memo(s) could not be saved" in page.read_text()
    assert "4 event(s)" in page.read_text()
    store = Store(directory)
    assert store.problems() == []
    store.close()


def test_a_page_that_fails_keeps_what_was_lost(ready, directory, monkeypatch):
    store = Store(directory)
    store.report("3 memo(s) could not be saved.")
    model = Verified(notes=ModelDown("Ollama is not answering"))
    monkeypatch.setattr(cli, "Ollama", lambda url, name: model)
    assert cli.main(["digest", "page"]) == 1
    assert store.problems() == ["3 memo(s) could not be saved."]
    store.close()


def test_daily_runs_our_own_digest_through_the_secret_tool(directory, monkeypatch):
    seen = {}

    def tick(where, digest, *, now, at, run, notify):
        seen.update(where=where, digest=digest, at=at)
        return 0

    monkeypatch.setattr(cli.daily, "tick", tick)
    monkeypatch.setattr(cli.signal, "signal", lambda *a: None)
    assert cli.main(["digest", "daily", "--at", "06:30", "--through", "/x/fnox exec --"]) == 0
    assert seen["digest"] == ["/x/fnox", "exec", "--", cli.daily.own_command(), "digest"]
    assert (seen["at"].hour, seen["at"].minute) == (6, 30)
    assert seen["where"] == directory
