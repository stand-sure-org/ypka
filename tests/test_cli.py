import pytest

from ypka import cli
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
        assert cli.main(["digest", "collect"]) == 2


def test_collect_gives_up_soon_when_nats_is_down(monkeypatch, capsys):
    monkeypatch.setattr(cli.seesaw, "CONNECT_S", 0.3)
    monkeypatch.setenv("SEESAW_NATS_URL", "nats://127.0.0.1:1")
    assert cli.main(["digest", "collect"]) == 1
    assert "127.0.0.1" not in capsys.readouterr().err
