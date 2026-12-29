import json
from types import SimpleNamespace

import pytest
from nats.errors import NoRespondersError

from ypka.email.sightings import PAGE, Incomplete, asker, read, schaumbett


class Memory:
    """Answers as Schaumbett's ``recent`` does: newest first, ``until`` inclusive, whole seconds."""

    def __init__(self, times_ms):
        self.items = sorted(((t, f"i{n}") for n, t in enumerate(times_ms)), reverse=True)
        self.asked = []

    async def __call__(self, what, body):
        assert what == "recent"
        self.asked.append(body)
        since, until = int(body["since"]), int(body["until"])
        held = [(t, i) for t, i in self.items if since <= t <= until][: body["limit"]]
        return {"hits": [hit(t, i) for t, i in held]}


def hit(ms, key):
    whole = ms // 1000
    clock = f"{whole // 3600:02}:{whole // 60 % 60:02}:{whole % 60:02}"
    return {
        "id": key,
        "captured_at": f"2026-01-02T{clock}+00:00",
        "app": "Mail",
        "title": "An invented title",
        "url": None,
        "snippet": "SECRET BODY",
    }


DAY = 1_767_312_000  # 2026-01-02T00:00:00Z


class Shifted(Memory):
    async def __call__(self, what, body):
        moved = {k: str(int(body[k]) - DAY * 1000) for k in ("since", "until")}
        return await super().__call__(what, body | moved)


async def test_all_pages_are_read_once_and_in_order():
    memory = Shifted([n * 700 for n in range(3 * PAGE)])
    got = await read(memory, DAY, DAY + 3600)
    assert len(got) == 3 * PAGE
    assert [s.at for s in got] == sorted(s.at for s in got)


async def test_items_of_one_second_that_a_page_cuts_are_not_lost():
    times = [10_000 + n for n in range(30)] + [20_000 + n * 1000 for n in range(PAGE - 10)]
    assert len(await read(Shifted(times), DAY, DAY + 3600)) == len(times)


async def test_a_second_fuller_than_a_page_is_said_and_not_skipped():
    with pytest.raises(Incomplete):
        await read(Shifted([5_000 + n for n in range(PAGE + 5)]), DAY, DAY + 3600)


async def test_the_text_is_dropped_at_the_door():
    got = await read(Shifted([1000]), DAY, DAY + 60)
    assert "SECRET" not in repr(got)
    assert not any("SECRET" in str(getattr(s, n)) for s in got for n in s.__slots__)


async def test_a_refusal_is_an_error_and_does_not_quote_it():
    async def refuses(what, body):
        return {"error": "An invented title"}

    with pytest.raises(Incomplete) as caught:
        await read(refuses, DAY, DAY + 60)
    assert "invented" not in json.dumps(str(caught.value))


async def test_nothing_held_is_an_empty_list():
    assert await read(Shifted([]), DAY, DAY + 60) == []


async def test_the_order_within_a_second_is_kept():
    got = await read(Shifted([5_100, 5_500, 5_900]), DAY, DAY + 60)
    assert [s.id for s in got] == ["i0", "i1", "i2"]


@pytest.mark.parametrize(
    "bad",
    [
        {"captured_at": "2026-01-02T00:00:01"},
        {"captured_at": None},
        {"id": None},
        {"id": ""},
        {"title": 3},
        {"url": ["An invented title"]},
        {"app": 1},
    ],
)
async def test_a_hit_of_another_shape_is_an_error(bad):
    async def answers(what, body):
        return {"hits": [hit(1000, "a") | bad]}

    with pytest.raises(Incomplete) as caught:
        await read(answers, DAY, DAY + 60)
    assert "invented" not in str(caught.value)


@pytest.mark.parametrize("answer", [None, [], {"hits": [None]}, {"hits": None}])
async def test_an_answer_of_another_shape_is_an_error(answer):
    async def answers(what, body):
        return answer

    with pytest.raises(Incomplete):
        await read(answers, DAY, DAY + 60)


# --- the connection ---


class Server:
    def __init__(self, answer):
        self.answer, self.asked = answer, []

    async def request(self, subject, data, timeout):
        self.asked.append((subject, json.loads(data)))
        if isinstance(self.answer, Exception):
            raise self.answer
        return SimpleNamespace(data=self.answer)


async def test_a_request_goes_to_schaumbetts_service():
    server = Server(b'{"hits": []}')
    assert await asker(server)("recent", {"limit": 5}) == {"hits": []}
    assert server.asked == [("schaumbett.v1.recent", {"limit": 5})]


@pytest.mark.parametrize(
    "answer",
    [b"An invented title", b"\xff", NoRespondersError(), TimeoutError("An invented title")],
)
async def test_a_failed_request_quotes_nothing(answer):
    with pytest.raises(Incomplete) as caught:
        await asker(Server(answer))("recent", {})
    assert "invented" not in str(caught.value)
    assert caught.value.__suppress_context__


async def test_only_this_mac_is_asked():
    with pytest.raises(ValueError, match="loopback"):
        async with schaumbett("x", "nats://example.com:4222"):
            pass


async def test_a_server_that_is_down_is_said_without_its_address(monkeypatch):
    monkeypatch.setattr("ypka.email.sightings.CONNECT_S", 0.2)
    with pytest.raises(Incomplete) as caught:
        async with schaumbett("x", "nats://127.0.0.1:1"):
            pass
    assert "127" not in str(caught.value)
