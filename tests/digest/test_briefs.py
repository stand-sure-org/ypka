import pytest

from tests.digest.test_page import item
from ypka.digest.briefs import waiting
from ypka.digest.items import Ref

URL = "https://github.com/acme/beta/pull/6"


def asks(url=URL, state="open", kind="waiting on you", **more):
    return item("Review #6", kind, refs={6: Ref("beta", "Parse it", url, state, 6)}, **more)


def test_a_waiting_pull_request_gets_a_brief_once():
    assert waiting([asks(), asks()], ["Acme/Beta"]) == {URL: ("Acme/Beta", 6)}


@pytest.mark.parametrize("state", ["draft", ""])
def test_one_whose_state_is_not_final_does_too(state):
    assert waiting([asks(state=state)], ["acme/beta"])


@pytest.mark.parametrize(
    "other",
    [
        asks(state="merged"),
        asks(state="closed"),
        asks(kind="open"),
        asks(over=True),
        asks("https://github.com/acme/beta/issues/6"),
        asks("https://github.com/acme/unlisted/pull/6"),
        asks("https://example.com/acme/beta/pull/6"),
    ],
)
def test_anything_else_does_not(other):
    assert waiting([other], ["acme/beta"]) == {}
