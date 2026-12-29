"""The review pass (D9): the saved pages with buttons, on loopback only, for the owner's browser.

The pages hold text from a private screen, and other programs and web sites can reach a loopback
port. So reading takes a cookie that only the link printed or opened at the start gives, once, and
every change also takes a token that only the page holds."""

from __future__ import annotations

import re
import secrets
import sqlite3
import sys
import threading
import time
from collections.abc import Callable
from html import escape
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from ypka.digest import saved
from ypka.digest.group import PAGE_TITLE
from ypka.digest.items import PENDING
from ypka.digest.marks import FOLLOW, OK, VERDICTS, WRONG, Marks

HOST = "127.0.0.1"
MOST_BYTES = 2_048
NO_MARK = "none"
COOKIE = "ypka"
_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
    "form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
    # Not no-referrer: a browser then sends "Origin: null" with the page's own buttons.
    "Referrer-Policy": "same-origin",
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Cross-Origin-Resource-Policy": "same-origin",
}
_STYLE = """
form { display: inline } .marks { margin: .2rem 0 .6rem } button { font: inherit; font-size: .8rem }
button[aria-pressed=true] { font-weight: bold; outline: 2px solid }
"""
_ROW = re.compile(r'<li id="(d\d+)">(.*?)</li>', re.DOTALL)
"""An item on a saved page. All text there is escaped, so none can look like this."""


class Review(ThreadingHTTPServer):
    """Threads, since a browser may open a connection and say nothing on it for a while."""

    daemon_threads = True

    def __init__(self, directory: Path, port: int = 0) -> None:
        self.directory = directory
        self.pages = directory / "pages"
        self.session = secrets.token_urlsafe(32)
        self.token = secrets.token_urlsafe(32)
        self._key: str | None = secrets.token_urlsafe(32)
        self._once = threading.Lock()
        self.mount = f"/{secrets.token_urlsafe(12)}"
        """A browser sends a cookie to every port of a host, but only below its path. No other
        server on this Mac knows this one, so none is sent the cookie."""
        super().__init__((HOST, port), _Handler)
        self.origin = f"http://{HOST}:{self.server_port}"

    @property
    def link(self) -> str:
        """Works once, so it does no harm in a browser's history or on a captured screen."""
        return f"{self.origin}/open/{self._key}"

    def redeem(self, key: str) -> bool:
        with self._once:
            good = self._key is not None and _same(key, self._key)
            if good:
                self._key = None
            return good

    def handle_error(self, request: Any, client_address: Any) -> None:
        """The type only: a traceback can quote the page."""
        print(f"ypka: a request failed ({type(sys.exception()).__name__})", file=sys.stderr)


class _Refused(Exception):
    def __init__(self, status: HTTPStatus, why: str) -> None:
        super().__init__(why)
        self.status = status


class _Handler(BaseHTTPRequestHandler):
    server: Review
    timeout = 10

    def do_GET(self) -> None:
        self._answer(self._get)

    def do_POST(self) -> None:
        self._answer(self._post)

    def _answer(self, act: Callable[[], None]) -> None:
        try:
            if self.headers.get_all("Host") != [self.server.origin.removeprefix("http://")]:
                raise _Refused(HTTPStatus.FORBIDDEN, "This address is not the review page's.")
            act()
        except _Refused as exc:
            self._send(exc.status, _plain(str(exc)))
        except saved.NotAPage:
            self._send(HTTPStatus.NOT_FOUND, _plain("There is no such page."))
        except (sqlite3.Error, OSError, KeyError, TypeError, ValueError) as exc:
            if isinstance(exc, ConnectionError | TimeoutError):  # OSErrors: the browser went away
                raise
            why = "The page or your marks could not be read or saved."
            self._send(HTTPStatus.INTERNAL_SERVER_ERROR, _plain(why))

    def _get(self) -> None:
        if self.path.startswith("/open/"):
            if not self.server.redeem(self.path.removeprefix("/open/")):
                raise _Refused(HTTPStatus.FORBIDDEN, _AGAIN)
            newest = next(iter(saved.names(self.server.pages)), None)
            cookie = f"{COOKIE}={self.server.session}; Path={self.server.mount}/"
            cookie += "; HttpOnly; SameSite=Strict"
            self._go(f"/page/{newest}" if newest else "/", {"Set-Cookie": cookie})
            return
        path = self._known()
        if path == "/":
            self._send(HTTPStatus.OK, self._with_marks(self._list))
        elif path.startswith("/page/"):
            name = path.removeprefix("/page/")
            self._send(HTTPStatus.OK, self._with_marks(lambda marks: self._page(name, marks)))
        else:
            raise _Refused(HTTPStatus.NOT_FOUND, "There is no such page.")

    def _post(self) -> None:
        path = self._known()
        form = self._form(path)
        name = form["page"]
        items = {i["id"]: i for i in saved.load(self.server.pages, name)["items"]}
        if path == "/mark":
            item, verdict = items.get(form["item"]), form["verdict"]
            if item is None or verdict not in (*VERDICTS, NO_MARK):
                raise _Refused(HTTPStatus.BAD_REQUEST, "There is no such item or mark.")
            self._with_marks(lambda marks: _mark(marks, name, item, verdict))
            self._go(f"/page/{name}#{item['id']}")
        elif path == "/missed" and form["change"] in ("more", "fewer"):
            change = 1 if form["change"] == "more" else -1
            self._with_marks(lambda marks: marks.missed(name, change))
            self._go(f"/page/{name}#missed")
        else:
            raise _Refused(HTTPStatus.BAD_REQUEST, "There is no such change.")

    def _known(self) -> str:
        """What is asked for, below the mount, by a browser that was given the cookie."""
        try:
            morsel = SimpleCookie(self.headers.get("Cookie", "")).get(COOKIE)
        except CookieError:
            morsel = None
        if morsel is None or not _same(morsel.value, self.server.session):
            raise _Refused(HTTPStatus.FORBIDDEN, _AGAIN)
        if not self.path.startswith(f"{self.server.mount}/"):
            raise _Refused(HTTPStatus.NOT_FOUND, "There is no such page.")
        return self.path.removeprefix(self.server.mount)

    def _form(self, path: str) -> dict[str, str]:
        """The fields of a form that this server's own page sent."""
        origins = self.headers.get_all("Origin", [self.server.origin])
        sites = self.headers.get_all("Sec-Fetch-Site", ["same-origin"])
        if origins != [self.server.origin] or sites != ["same-origin"]:
            raise _Refused(HTTPStatus.FORBIDDEN, "Another site sent this.")
        length = self.headers.get("Content-Length", "")
        if not (length.isascii() and length.isdigit()) or int(length) > MOST_BYTES:
            raise _Refused(HTTPStatus.BAD_REQUEST, "That is not a form of this page.")
        try:
            fields = parse_qs(self.rfile.read(int(length)).decode("ascii"), max_num_fields=8)
        except ValueError:
            fields = {}
        form = {name: values[0] for name, values in fields.items() if len(values) == 1}
        if not _same(form.get("token", ""), self.server.token):
            raise _Refused(HTTPStatus.FORBIDDEN, "This page is from an earlier run. Reload it.")
        needed = {"/mark": {"page", "item", "verdict"}, "/missed": {"page", "change"}}
        if not needed.get(path, {"?"}) <= form.keys():
            raise _Refused(HTTPStatus.BAD_REQUEST, "That is not a form of this page.")
        return form

    def _with_marks[T](self, use: Callable[[Marks], T]) -> T:
        """A connection for each request, since each has its own thread."""
        marks = Marks(self.server.directory)
        try:
            return use(marks)
        finally:
            marks.close()

    def _page(self, name: str, marks: Marks) -> str:
        kinds = {i["id"]: i["kind"] for i in saved.load(self.server.pages, name)["items"]}
        mine = marks.on(name)
        try:
            page = (self.server.pages / f"{name}.html").read_text(encoding="utf-8")
        except FileNotFoundError:
            raise saved.NotAPage from None

        def buttons(m: re.Match[str]) -> str:
            item = m[1]
            if item not in kinds:
                return m[0]
            form = self._buttons(name, item, kinds[item] in PENDING, mine.get(item))
            return f'<li id="{item}">{m[2]}{form}</li>'

        page = _ROW.sub(buttons, page)
        page = page.replace('content="no-referrer"', 'content="same-origin"', 1)
        page = page.replace("</style>", f"{_STYLE}</style>", 1)
        page = page.replace(
            "<body>", f'<body><p><a href="{self.server.mount}/">All pages</a></p>', 1
        )
        return page.replace("</body>", f"{self._missed(name, marks.missing(name))}</body>", 1)

    def _buttons(self, name: str, item: str, pending: bool, mark: str | None) -> str:
        labels = {
            OK: "OK, dealt with" if pending else "OK",
            WRONG: "Wrong",
            FOLLOW: "Follow up",
        }
        out = []
        for verdict, label in labels.items():
            on = verdict == mark
            out.append(
                f'<button name="verdict" value="{NO_MARK if on else verdict}" '
                f'aria-pressed="{str(on).lower()}">{label}</button>'
            )
        hidden = self._hidden(page=name, item=item)
        form = (
            f'<form method="post" action="{self.server.mount}/mark">{hidden}{" ".join(out)}</form>'
        )
        return f'<div class="marks">{form}</div>'

    def _missed(self, name: str, missing: int) -> str:
        fewer = '<button name="change" value="fewer">One fewer</button>' if missing else ""
        action = f"{self.server.mount}/missed"
        return (
            '<h2 id="missed">Missed</h2><p>Important things that this page should have had: '
            f'{missing}. <form method="post" action="{action}">{self._hidden(page=name)}'
            f'<button name="change" value="more">It missed one</button> {fewer}</form></p>'
        )

    def _hidden(self, **fields: str) -> str:
        fields["token"] = self.server.token
        return "".join(
            f'<input type="hidden" name="{k}" value="{escape(v)}">' for k, v in fields.items()
        )

    def _list(self, marks: Marks) -> str:
        rows = []
        for name in saved.names(self.server.pages):
            try:
                n = len(saved.load(self.server.pages, name)["items"])
            except (saved.NotAPage, KeyError, TypeError):
                continue
            day = f"{name[:10]} {name[11:13]}:{name[13:15]}"
            seen = f"{n} items, {len(marks.on(name))} marked"
            rows.append(f'<li><a href="{self.server.mount}/page/{name}">{day}</a>: {seen}</li>')
        s = marks.score()
        return _html(
            f"<h1>Pages</h1><ul>{''.join(rows)}</ul>"
            f"<p>So far: {s.marked} items marked on {s.pages} pages, {s.wrong} of them wrong. "
            f"{s.missed} important things missed.</p>"
            if rows
            else "<h1>Pages</h1><p>There is no page yet.</p>"
        )

    def _go(self, where: str, headers: dict[str, str] | None = None) -> None:
        self._send(
            HTTPStatus.SEE_OTHER, "", {"Location": self.server.mount + where} | (headers or {})
        )

    def _send(self, status: HTTPStatus, page: str, headers: dict[str, str] | None = None) -> None:
        body = page.encode()
        self.send_response(status)
        for name, value in (_HEADERS | (headers or {})).items():
            self.send_header(name, value)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """For what the base class refuses. Its own page repeats the request."""
        self._send(HTTPStatus(code), _plain("This server does not do that."))

    def version_string(self) -> str:
        return "ypka"

    def log_message(self, format: str, *args: Any) -> None:
        """Nothing: a request line can hold the link's key."""


_AGAIN = "This link was used before, or is not from this run. Run ypka digest review again."


def _mark(marks: Marks, page: str, item: dict[str, Any], verdict: str) -> None:
    if verdict == NO_MARK:
        marks.clear(page, item["id"])
    else:
        now = time.time_ns() // 1_000_000
        marks.set(page, item["id"], saved.key_of(page, item), verdict, now)


def _same(given: str, wanted: str) -> bool:
    return secrets.compare_digest(given.encode(), wanted.encode())


def _plain(words: str) -> str:
    return _html(f"<p>{escape(words)}</p>")


def _html(body: str) -> str:
    """The title keeps these pages out of the next digest, as it does the digest's own."""
    return (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
        f"<title>{PAGE_TITLE} review</title><style>:root {{ color-scheme: light dark }} "
        "body { font: 16px/1.5 system-ui, sans-serif; max-width: 46rem; margin: 2rem auto; "
        f"padding: 0 1rem }}</style></head><body>{body}</body></html>\n"
    )
