import stat

import pytest

from ypka.digest.store import HOUR_MS, KEEP_MS, Busy, Store, locked

MEMO = {"id": "01A", "ts_ms": 1000, "app": "Chrome"}
PAYLOAD = {"window": {"title": "Docs", "url": "https://x.test/a"}, "content": {"text": "hello"}}


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "d")
    yield s
    s.close()


def test_a_repeated_memo_is_one_event(store):
    store.save(MEMO, PAYLOAD)
    store.save(MEMO, PAYLOAD)
    [event] = store.events()
    assert (event.title, event.url, event.text) == ("Docs", "https://x.test/a", "hello")


def test_a_repeat_whose_payload_has_expired_keeps_the_text(store):
    store.save(MEMO, PAYLOAD)
    store.save(MEMO, None)
    assert store.events()[0].text == "hello"


def test_a_payload_replaces_a_row_saved_without_one(store):
    store.save(MEMO, None)
    store.save(MEMO, PAYLOAD)
    assert store.events()[0].text == "hello"


def test_a_visual_payload_without_content_or_title(store):
    store.save(MEMO, {"window": {"title": None, "url": None}, "content": None})
    assert store.events()[0].text == ""


def test_events_survive_a_restart_in_time_order(tmp_path):
    first = Store(tmp_path)
    first.save(MEMO | {"id": "01B", "ts_ms": 2000}, PAYLOAD)
    first.save(MEMO, PAYLOAD)
    first.close()
    again = Store(tmp_path)
    assert [e.id for e in again.events()] == ["01A", "01B"]
    again.close()


def test_delete_keeps_events_that_arrived_meanwhile(store):
    store.save(MEMO, PAYLOAD)
    store.save(MEMO | {"id": "01B"}, PAYLOAD)
    store.delete(["01A"])
    assert [e.id for e in store.events()] == ["01B"]


def test_old_text_is_dropped_even_if_no_digest_was_written(store):
    now = 100 * HOUR_MS
    store.save(MEMO | {"id": "old", "ts_ms": now - KEEP_MS - 1}, PAYLOAD)
    store.save(MEMO | {"id": "new", "ts_ms": now - KEEP_MS}, PAYLOAD)
    assert store.expire(now) == 1
    assert [e.id for e in store.events()] == ["new"]


def test_deleted_text_is_not_left_in_the_file(tmp_path):
    s = Store(tmp_path)
    s.save(MEMO, PAYLOAD | {"content": {"text": "zebra-crossing-7731"}})
    assert b"zebra-crossing" in (tmp_path / "events.db").read_bytes()
    s.delete(["01A"])
    s.close()
    assert b"zebra-crossing" not in b"".join(p.read_bytes() for p in tmp_path.iterdir())


def test_files_are_for_the_owner_only(tmp_path):
    d = tmp_path / "d"
    d.mkdir(mode=0o755)
    with locked(d):
        Store(d).close()
    assert stat.S_IMODE(d.stat().st_mode) == 0o700
    assert {stat.S_IMODE(p.stat().st_mode) for p in d.iterdir()} == {0o600}


def test_a_symlink_is_refused(tmp_path):
    (tmp_path / "events.db").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(OSError, match=r"symbolic|symlink"):
        Store(tmp_path)


def test_one_run_at_a_time(tmp_path):
    with locked(tmp_path), pytest.raises(Busy), locked(tmp_path):
        pass
    with locked(tmp_path):
        pass
