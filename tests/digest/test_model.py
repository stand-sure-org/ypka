import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from ypka.digest.model import ModelDown, Ollama, Unreadable, ask

SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["a", "b"]},
        "from": {"type": "array", "maxItems": 2, "items": {"type": "integer"}},
    },
    "required": ["kind", "from"],
}


class Says:
    name = "says"

    def __init__(self, reply):
        self.reply = reply

    def chat(self, system, user, schema, tokens):
        return self.reply


def test_a_reply_that_fits():
    assert ask(Says('{"kind": "a", "from": [1]}'), "", "", SCHEMA, 9) == {"kind": "a", "from": [1]}


@pytest.mark.parametrize(
    "reply",
    [
        '{"kind": "a", "from": [1',
        "[]",
        '{"kind": "a"}',
        '{"kind": "c", "from": []}',
        '{"kind": "a", "from": ["1"]}',
        '{"kind": "a", "from": [true]}',
        '{"kind": "a", "from": [1, 2, 3]}',
    ],
)
def test_a_reply_that_does_not_fit_is_unreadable(reply):
    with pytest.raises(Unreadable):
        ask(Says(reply), "", "", SCHEMA, 9)


@pytest.mark.parametrize(
    "url",
    ["http://models.example.com:11434", "http://127.0.0.1.example.com", "file:///etc/hosts", "x"],
)
def test_a_model_on_another_machine_is_refused(url):
    with pytest.raises(ValueError, match="loopback"):
        Ollama(url, "m")


@pytest.fixture
def server():
    """A stand-in for Ollama: ``routes`` maps a path to (status, document)."""
    routes, got = {}, []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            got.append((self.path, body))
            status, doc = routes[self.path]
            self.send_response(status)
            if status == 302:
                self.send_header("Location", doc)
                doc = {}
            self.end_headers()
            self.wfile.write(json.dumps(doc).encode())

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}", routes, got
    httpd.shutdown()
    httpd.server_close()


def test_the_request_offers_no_tools_and_refuses_a_cut_prompt(server, monkeypatch):
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")  # not used
    url, routes, got = server
    routes["/api/chat"] = (200, {"message": {"content": "{}"}, "done_reason": "stop"})
    assert Ollama(url, "m").chat("sys", "user", SCHEMA, 9) == "{}"
    [(_, body)] = got
    assert "tools" not in body
    assert body["truncate"] is False
    assert body["shift"] is False
    assert body["format"] == SCHEMA


@pytest.mark.parametrize(
    "answer",
    [
        (200, {"message": {"content": "{}"}, "done_reason": "length"}),
        (200, {"unexpected": 1}),
        (400, {"error": "too long"}),
        (302, "http://127.0.0.1:1/elsewhere"),
    ],
)
def test_a_cut_or_refused_request_is_unreadable(server, answer):
    url, routes, _ = server
    routes["/api/chat"] = answer
    with pytest.raises(Unreadable):
        Ollama(url, "m").chat("", "", SCHEMA, 9)


def test_no_server_is_not_an_unreadable_reply():
    with pytest.raises(ModelDown):
        Ollama("http://127.0.0.1:1", "m").chat("", "", SCHEMA, 9)


def test_a_model_that_runs_in_the_cloud_is_refused(server):
    url, routes, _ = server
    routes["/api/show"] = (200, {"remote_host": "https://ollama.com:443", "remote_model": "big"})
    with pytest.raises(ValueError, match="cloud"):
        Ollama(url, "a-local-alias").verify()


@pytest.mark.parametrize("name", ["big:cloud", "big:120b-cloud"])
def test_a_cloud_name_is_refused_without_asking(name):
    with pytest.raises(ValueError, match="cloud"):
        Ollama("http://127.0.0.1:1", name).verify()


def test_a_model_that_is_not_installed(server):
    url, routes, _ = server
    routes["/api/show"] = (404, {"error": "not found"})
    with pytest.raises(ModelDown, match="m is not installed"):
        Ollama(url, "m").verify()


def test_a_local_model_is_accepted(server):
    url, routes, _ = server
    routes["/api/show"] = (200, {"details": {}})
    Ollama(url, "m").verify()
