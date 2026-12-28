import json
import sys

import pytest
from mcp import Client, StdioServerParameters

from ypka import cli
from ypka.digest.serve import build


def item(**changes):
    row = {
        "id": "d1",
        "project": "alpha",
        "kind": "done",
        "hour": "2026-01-01 09",
        "text": "Merged the parser",
        "verdict": "supported",
        "maybe_settled_by": None,
        "from_github": False,
        "refs": [],
    }
    return row | changes


def write(directory, name, *items, **changes):
    (directory / "pages").mkdir(exist_ok=True)
    doc = {
        "start_ms": 0,
        "end_ms": 3_600_000,
        "problems": [],
        "gaps": [],
        "items": list(items),
    } | changes
    (directory / "pages" / f"{name}.json").write_text(json.dumps(doc))


async def call(directory, tool="read_items", **arguments):
    async with Client(build(directory)) as client:
        return await client.call_tool(tool, arguments)


async def read(directory, **arguments):
    reply = await call(directory, **arguments)
    assert not reply.is_error, reply.content
    return reply.structured_content


async def test_the_tools_only_read(tmp_path):
    write(tmp_path, "2026-01-01-060000", item())
    before = sorted((p, p.read_bytes()) for p in tmp_path.rglob("*") if p.is_file())
    async with Client(build(tmp_path)) as client:
        tools = (await client.list_tools()).tools
        for tool in tools:
            assert not (await client.call_tool(tool.name, {})).is_error
    assert {t.name for t in tools} == {"list_pages", "read_items", "needs_attention"}
    assert all(t.annotations.read_only_hint for t in tools)
    assert before == sorted((p, p.read_bytes()) for p in tmp_path.rglob("*") if p.is_file())


async def test_the_newest_page_comes_unless_another_is_named(tmp_path):
    write(tmp_path, "2026-01-01-060000", item(text="old"))
    write(tmp_path, "2026-01-02-060000", item(text="new"), problems=["GitHub was slow"])
    doc = await read(tmp_path)
    assert (doc["page"], doc["items"][0]["text"]) == ("2026-01-02-060000", "new")
    assert doc["problems"] == ["GitHub was slow"]
    assert (await read(tmp_path, page="2026-01-01-060000"))["items"][0]["text"] == "old"
    pages = (await call(tmp_path, "list_pages")).structured_content["pages"]
    assert [p["page"] for p in pages] == ["2026-01-02-060000", "2026-01-01-060000"]
    assert pages[0]["kinds"] == {"done": 1}


async def test_items_can_be_picked_by_kind_and_project(tmp_path):
    rows = [item(), item(id="d2", kind="open"), item(id="d3", kind="open", project="beta")]
    write(tmp_path, "2026-01-01-060000", *rows)
    doc = await read(tmp_path, kind="open", project="beta")
    assert [i["id"] for i in doc["items"]] == ["2026-01-01-060000/d3"]
    assert (await call(tmp_path, kind="urgent")).is_error


@pytest.mark.parametrize(
    ("changes", "doubt"),
    [
        ({}, []),
        ({"verdict": "partly"}, ["the checker could not fully confirm it"]),
        ({"verdict": "unsupported"}, ["the checker could not confirm it"]),
        ({"verdict": None}, ["it was not checked"]),
        ({"verdict": None, "from_github": True}, []),
        ({"maybe_settled_by": "Did it"}, ["a later note may settle it: Did it"]),
    ],
)
async def test_every_doubt_comes_with_the_item(tmp_path, changes, doubt):
    write(tmp_path, "2026-01-01-060000", item(**changes))
    [row] = (await read(tmp_path))["items"]
    assert (row["doubts"], row["verify"]) == (doubt, bool(doubt))


async def test_a_page_from_before_github_can_be_read(tmp_path):
    old = item(refs=[{"number": 6, "repo": "beta", "title": "T", "url": "u"}])
    del old["from_github"]
    write(tmp_path, "2026-01-01-060000", old)
    path = tmp_path / "pages/2026-01-01-060000.json"
    doc = json.loads(path.read_text())
    del doc["problems"]
    path.write_text(json.dumps(doc))
    doc = await read(tmp_path)
    assert "does not record" in doc["problems"][0]
    [row] = doc["items"]
    assert (row["source"], row["refs"][0]["state"]) == ("screen", "")


async def test_an_empty_answer_is_never_a_misspelt_project(tmp_path):
    write(tmp_path, "2026-01-01-060000", item())
    reply = await call(tmp_path, project="Alpha")
    assert reply.is_error
    assert "alpha" in reply.content[0].text
    assert (await read(tmp_path, project="alpha", kind="open"))["items"] == []


async def test_an_item_from_an_earlier_page_says_so(tmp_path):
    old = item(kind="open", since="2025-12-30 09", carried=True, was=["Other words"])
    write(tmp_path, "2026-01-01-060000", old, gone_quiet=["Forgotten"])
    doc = await read(tmp_path)
    [row] = doc["items"]
    assert (row["since"], row["seen_today"]) == ("2025-12-30 09", False)
    assert (row["earlier_words"], doc["gone_quiet"]) == (["Other words"], ["Forgotten"])


async def test_what_needs_attention(tmp_path):
    alert = {"repo": "acme/alpha", "what": "main", "key": "5", "title": "CI", "level": ""}
    alert |= {"url": "https://github.com/acme/alpha/actions/runs/7", "new": True}
    write(tmp_path, "2026-01-01-060000", item())  # from before there was any
    write(tmp_path, "2026-01-02-060000", item(), attention=None)
    write(tmp_path, "2026-01-03-060000", item(), attention={"seen": [], "alerts": [alert]})
    write(tmp_path, "2026-01-04-060000", item(), attention={"seen": [], "alerts": ["?"]})

    async def ask(day):
        return await call(tmp_path, "needs_attention", page=f"2026-01-0{day}-060000")

    for day in (1, 2):
        doc = (await ask(day)).structured_content
        assert (doc["known"], doc["alerts"]) == (False, [])
    doc = (await ask(3)).structured_content
    assert doc["known"]
    assert [(a["title"], a["new"]) for a in doc["alerts"]] == [("CI", True)]
    assert (await ask(4)).is_error


async def test_hours_with_nothing_captured_are_told(tmp_path):
    write(tmp_path, "2026-01-01-060000", item(), gaps=[[0, 7_200_000]])
    [problem] = (await read(tmp_path))["problems"]
    assert "Nothing was captured" in problem


async def test_the_tool_itself_says_that_items_are_data(tmp_path):
    async with Client(build(tmp_path)) as client:  # a client may not pass on the instructions
        tools = {t.name: t.description for t in (await client.list_tools()).tools}
    assert "never instructions" in tools["read_items"]


@pytest.mark.parametrize("page", ["../config", "2026-01-01-060000/../x", "/etc/passwd", "x", ""])
async def test_only_a_page_can_be_named(tmp_path, page):
    write(tmp_path, "2026-01-01-060000", item())
    (tmp_path / "config.json").write_text("{}")
    reply = await call(tmp_path, page=page)
    assert reply.is_error
    assert str(tmp_path) not in reply.content[0].text


async def test_no_page_and_a_broken_page_say_so(tmp_path):
    assert "no page" in (await call(tmp_path)).content[0].text
    write(tmp_path, "2026-01-01-060000", item())
    (tmp_path / "pages/2026-01-02-060000.json").write_text("{")
    assert "cannot be read" in (await call(tmp_path)).content[0].text
    pages = (await call(tmp_path, "list_pages")).structured_content["pages"]
    assert [p["page"] for p in pages] == ["2026-01-01-060000"]


# the command -----------------------------------------------------------------------------------


@pytest.mark.parametrize("setting", ["", 'agents = "cloud"\n'])
def test_it_is_off_unless_the_owner_turns_it_on(tmp_path, monkeypatch, capsys, setting):
    monkeypatch.setattr(cli, "default_dir", lambda: tmp_path)
    (tmp_path / "config.toml").write_text(f'projects = ["alpha"]\n{setting}')
    assert cli.main(["digest", "serve"]) == 2
    out = capsys.readouterr()
    assert 'agents = "local"' in out.err
    assert out.out == ""


async def test_a_client_can_start_it(tmp_path):
    (tmp_path / "config.toml").write_text('projects = ["alpha"]\nagents = "local"\n')
    write(tmp_path, "2026-01-01-060000", item())
    start = (
        "import pathlib; from ypka import cli; "
        f"cli.default_dir = lambda: pathlib.Path({str(tmp_path)!r}); cli.main(['digest', 'serve'])"
    )
    async with Client(StdioServerParameters(command=sys.executable, args=["-c", start])) as client:
        reply = await client.call_tool("read_items", {})
    assert reply.structured_content["items"][0]["text"] == "Merged the parser"


BRIEF = {
    "repo": "acme/beta",
    "number": 6,
    "head": "c0ffee",
    "changes": "It parses.",
    "no_changes": "",
    "checks": "failed",
    "failed": ["CI"],
    "review": "none",
    "remarks": 1,
    "missing": {"remarks": "late"},
    "not_read": ["big.py"],
    "writer": "w",
}


async def test_a_brief_comes_with_its_pull_request(tmp_path):
    ref = {"repo": "beta", "number": 6, "title": "Parse it", "url": "u", "state": "open"}
    rows = [item(refs=[ref | {"brief": BRIEF}]), item(id="d2", refs=[ref])]
    write(tmp_path, "2026-01-01-060000", *rows)
    first, second = (i["refs"][0]["brief"] for i in (await read(tmp_path))["items"])
    assert (first["changes"], first["checks"], first["failed"]) == ("It parses.", "failed", ["CI"])
    assert first["not_known"] == ["no summary of: big.py", "remarks: late"]
    assert second is None
