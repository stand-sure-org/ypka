"""A model that answers from a script, and synthetic events."""

import json
import re

from ypka.digest.store import Event

MIN = 60_000


def ev(minute, title="repo", text="", app="Ghostty", url=""):
    return Event(f"{minute:06}", int(minute * MIN), app, title, url, text)


def note(text="Merged the parser", kind="done", project="alpha", sources=(1,)):
    return {"project": project, "kind": kind, "text": text, "sources": list(sources)}


class FakeModel:
    """``replies`` maps a word of the system prompt to a reply, or to a function of the user
    prompt. A reply that is not a string is sent as JSON; an exception is raised."""

    name = "fake"

    def __init__(self, **replies):
        self.replies = replies
        self.asked = []

    def chat(self, system, user, schema, tokens):
        step = next(
            s
            for s, word in (
                ("notes", "outcomes"),
                ("merge", "Merge notes"),
                ("settled", "was open earlier"),
                ("over", "An open item and one later note"),
                ("check", "Judge whether"),
                ("same", "same piece of work"),
                ("brief", "what a pull request changes"),
            )
            if word in system
        )
        self.asked.append((step, user))
        reply = self.replies.get(step, DEFAULTS[step])
        if callable(reply):
            reply = reply(user)
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, str) else json.dumps(reply)

    def steps(self):
        return [step for step, _ in self.asked]


def ids(user):
    """The numbers in square brackets that start a line: what the prompt offered."""
    return [int(n) for n in re.findall(r"^\[(\d+)\]", user, re.MULTILINE)]


def keep_all(user):
    """A merge that changes nothing."""
    rows = re.findall(r"^\[(\d+)\] \S+ \S+ (done|decided|waiting on you|open): (.*)$", user, re.M)
    return {"items": [{"kind": k, "text": t, "from": [int(n)]} for n, k, t in rows]}


DEFAULTS = {
    "notes": lambda user: {"items": [note(sources=ids(user)[:1])]},
    "merge": keep_all,
    "settled": {"settled_by": 0},
    "check": {"verdict": "supported"},
    "same": {"same_as": 0},
    "over": {"over": "no"},
    "brief": {"changes": "It changes something."},
}
