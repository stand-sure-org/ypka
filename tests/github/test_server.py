from mcp import Client

from tests.github.fakes import pull
from ypka.github.api import GitHub
from ypka.github.server import build


async def test_the_tools_say_that_they_only_read(hub):
    async with Client(build(GitHub({}, hub.base))) as client:
        tools = (await client.list_tools()).tools
    assert {t.name for t in tools} == {"look_up", "awaiting_review"}
    assert all(t.annotations.read_only_hint for t in tools)


async def test_both_tools_answer(hub):
    hub.issue("acme/beta", 6, state="open")
    hub.pulls("acme/beta", pull(1))
    async with Client(build(GitHub({"YPKA_GITHUB_TOKEN": "t"}, hub.base))) as client:
        found = await client.call_tool("look_up", {"refs": [{"repo": "acme/beta", "number": 6}]})
        waits = await client.call_tool("awaiting_review", {"repos": ["acme/beta"]})
    assert found.structured_content["items"][0]["state"] == "open"
    assert waits.structured_content["pulls"][0]["number"] == 1


async def test_a_missing_token_is_an_error_that_says_so(hub):
    async with Client(build(GitHub({}, hub.base))) as client:
        reply = await client.call_tool("look_up", {"refs": [{"repo": "acme/beta", "number": 6}]})
    assert reply.is_error
    assert "YPKA_GITHUB_TOKEN" in reply.content[0].text
