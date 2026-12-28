from mcp import Client

from tests.github.fakes import dependabot, pull
from ypka.github.api import GitHub
from ypka.github.server import build


async def test_the_tools_say_that_they_only_read(hub):
    async with Client(build(GitHub({}, hub.base))) as client:
        tools = (await client.list_tools()).tools
    assert {t.name for t in tools} == {"look_up", "awaiting_review", "needs_attention", "read_pull"}
    assert all(t.annotations.read_only_hint for t in tools)


async def test_the_tools_answer(hub):
    hub.quiet("acme/beta")
    hub.alerts("acme/beta", "dependabot", dependabot(3))
    hub.issue("acme/beta", 6, state="open")
    hub.pulls("acme/beta", pull(1))
    async with Client(build(GitHub({"YPKA_GITHUB_TOKEN": "t"}, hub.base))) as client:
        found = await client.call_tool("look_up", {"refs": [{"repo": "acme/beta", "number": 6}]})
        waits = await client.call_tool("awaiting_review", {"repos": ["acme/beta"]})
        no = await client.call_tool("read_pull", {"repo": "acme/beta", "number": 9})
        needs = await client.call_tool("needs_attention", {"repos": ["acme/beta"]})
    assert found.structured_content["items"][0]["state"] == "open"
    assert no.structured_content["pull"] is None
    assert "not found" in no.structured_content["why"]
    assert waits.structured_content["pulls"][0]["number"] == 1
    assert needs.structured_content["alerts"][0]["key"] == "3"


async def test_a_missing_token_is_said(hub):
    async with Client(build(GitHub({}, hub.base))) as client:
        reply = await client.call_tool("look_up", {"refs": [{"repo": "acme/beta", "number": 6}]})
    assert "YPKA_GITHUB_TOKEN" in reply.structured_content["items"][0]["why"]
