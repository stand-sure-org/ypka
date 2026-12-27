"""Local models only (DESIGN 4): loopback, no proxy, no redirect, no tools, no cloud model."""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.request
from typing import Any, Protocol
from urllib.parse import urlsplit

CONTEXT = 24_576
TIMEOUT_S = 600.0
"""Replies are a few thousand tokens at most, so one this late means the model is stuck."""

Schema = dict[str, Any]


class Unreadable(Exception):
    """This request got no usable reply. Another request may."""


class ModelDown(Exception):
    """No request will get a reply, so the run must stop and keep its events."""


class Model(Protocol):
    name: str

    def chat(self, system: str, user: str, schema: Schema, tokens: int) -> str: ...


def ask(model: Model, system: str, user: str, schema: Schema, tokens: int) -> Any:
    """The reply as data that fits ``schema``, which the model was asked for but may not obey."""
    try:
        doc = json.loads(model.chat(system, user, schema, tokens))
    except ValueError:
        raise Unreadable("not JSON") from None
    if not _fits(doc, schema):
        raise Unreadable("not the form asked for")
    return doc


def _fits(value: Any, schema: Schema) -> bool:
    """The few parts of JSON Schema the digest uses."""
    match schema["type"]:
        case "object":
            props = schema["properties"]
            return (
                isinstance(value, dict)
                and all(key in value for key in schema["required"])
                and all(_fits(v, props[k]) for k, v in value.items() if k in props)
            )
        case "array":
            return (
                isinstance(value, list)
                and len(value) <= schema["maxItems"]
                and all(_fits(v, schema["items"]) for v in value)
            )
        case "integer":
            return isinstance(value, int) and not isinstance(value, bool)
        case "string":
            return isinstance(value, str) and value in schema.get("enum", [value])
    raise AssertionError(schema["type"])


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class Ollama:
    def __init__(self, url: str, name: str) -> None:
        parts = urlsplit(url)
        if parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("the model address must be http on loopback")
        self.name = name
        self._url = url.rstrip("/")
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def verify(self) -> None:
        """Ollama also serves models that run on its own servers through this same address, and a
        local name can stand for one."""
        cloud = ValueError(f"{self.name} runs in the cloud; the digest uses local models only")
        if self.name.endswith((":cloud", "-cloud")):
            raise cloud
        try:
            doc = self._post("/api/show", {"model": self.name})
        except urllib.error.HTTPError as exc:
            what = "is not installed" if exc.code == 404 else f"failed ({exc.code})"
            raise ModelDown(f"the model {self.name} {what}") from None
        if doc.get("remote_host") or doc.get("remote_model"):
            raise cloud

    def chat(self, system: str, user: str, schema: Schema, tokens: int) -> str:
        body = {
            "model": self.name,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "format": schema,
            "stream": False,
            "think": False,
            # By default a prompt that is too long is cut, and a reply that fills the context
            # pushes the start of the prompt out, both without a word.
            "truncate": False,
            "shift": False,
            "keep_alive": "3m",
            "options": {"temperature": 0, "seed": 1, "num_ctx": CONTEXT, "num_predict": tokens},
        }
        try:
            doc = self._post("/api/chat", body)
        except urllib.error.HTTPError as exc:
            raise Unreadable(f"status {exc.code}") from None
        content = (doc.get("message") or {}).get("content")
        if doc.get("done_reason") != "stop" or not isinstance(content, str):
            raise Unreadable("cut short")
        return content

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        request = urllib.request.Request(  # noqa: S310 - http on loopback, checked above
            self._url + path, json.dumps(body).encode(), {"Content-Type": "application/json"}
        )
        try:
            with self._opener.open(request, timeout=TIMEOUT_S) as response:
                doc = json.loads(response.read())
        except urllib.error.HTTPError:
            raise
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise ModelDown(f"Ollama is not answering ({type(exc).__name__})") from None
        return doc if isinstance(doc, dict) else {}
