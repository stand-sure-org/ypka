from datetime import UTC

import pytest

from tests.digest.fakes import FakeModel, ev, ids, note
from ypka.digest import notes
from ypka.digest.group import group
from ypka.digest.model import ModelDown

PROJECTS = ["alpha", "beta"]


def write(model, *events):
    return notes.write(group(list(events), UTC), model, PROJECTS)


def test_each_hour_is_asked_once_and_keeps_its_date():
    model = FakeModel()
    result = write(model, ev(23 * 60, "a"), ev(23 * 60 + 5, "b"), ev(24 * 60 + 1, "c"))
    assert model.steps() == ["notes", "notes"]
    assert [(n.n, n.hour, n.sources) for n in result.notes] == [
        (1, "1970-01-01 23", [1]),
        (2, "1970-01-02 00", [3]),
    ]


def test_a_source_that_was_not_in_the_request_is_dropped():
    model = FakeModel(
        notes=lambda user: {
            "items": [note("real", sources=[2, 1, 2, 99]), note("made up", sources=[99])]
        }
    )
    result = write(model, ev(1, "a"), ev(61, "b"))
    # group 2 exists, but it was not shown in the first hour
    assert [(n.text, n.sources) for n in result.notes] == [("real", [1]), ("real", [2])]


def test_an_unreadable_reply_is_asked_again_in_halves():
    def reply(user):
        return "{" if len(ids(user)) > 1 else {"items": [note(sources=ids(user))]}

    result = write(FakeModel(notes=reply), ev(1, "a"), ev(2, "b"))
    assert [n.sources for n in result.notes] == [[1], [2]]
    assert result.failed == []


def test_one_window_is_halved_by_its_lines():
    def reply(user):
        both = "first line of text" in user and "second line of text" in user
        return "{" if both else {"items": [note(sources=[1])]}

    result = write(FakeModel(notes=reply), ev(1, text="first line of text\nsecond line of text"))
    assert len(result.notes) == 2
    assert result.failed == []


def test_a_half_that_fails_again_is_named_and_the_other_kept():
    def reply(user):
        return {"items": [note(sources=[2])]} if ids(user) == [2] else "{"

    result = write(FakeModel(notes=reply), ev(1, "a"), ev(2, "b"))
    assert [n.sources for n in result.notes] == [[2]]
    assert [g.title for g in result.failed] == ["a"]


def test_a_window_without_lines_is_not_asked_about_twice():
    model = FakeModel(notes="{")
    result = write(model, ev(1, "a"))
    assert model.steps() == ["notes"]
    assert [g.title for g in result.failed] == ["a"]


def test_a_full_hour_is_split_over_requests_and_nothing_is_left_out(monkeypatch):
    monkeypatch.setattr(notes, "ROOM", 1000)
    model = FakeModel()
    write(model, *(ev(i, f"w{i}", f"{i} " + "x" * 390) for i in range(1, 7)))
    assert len(model.asked) > 1
    assert [i for _, user in model.asked for i in ids(user)] == [1, 2, 3, 4, 5, 6]


def test_text_that_is_cut_is_counted():
    text = "\n".join(f"line {i} " + "x" * 300 for i in range(100))
    result = write(FakeModel(), ev(1, "long", text), ev(2, "short", "one short line"))
    assert [g.title for g in result.cut] == ["long"]


def test_a_model_that_is_down_stops_the_run():
    with pytest.raises(ModelDown):
        write(FakeModel(notes=ModelDown("gone")), ev(1))


def test_a_note_is_one_line():
    model = FakeModel(notes={"items": [note("two\n\nlines ")]})
    assert write(model, ev(1)).notes[0].text == "two lines"
