"""The review server, spoken to as a browser, another site and another program would."""

import http.client
import re
import stat
import threading
from datetime import UTC, datetime
from urllib.parse import urlencode

import pytest

from tests.digest.fakes import ev, note
from tests.digest.test_run import add, make
from ypka import cli
from ypka.digest import review
from ypka.digest.group import group
from ypka.digest.marks import FOLLOW, OK, Marks

NAME = "2026-01-02-060509"
EVIL = '</li><li id="d2"><script>alert(1)</script>'


class Browser:
    def __init__(self, server):
        self.server = server
        self.cookie = None

    def ask(self, method, path, form=None, **headers):
        """Below the mount, unless the path is a link. Header names have ``_`` for ``-``, and
        None leaves one out."""
        given = {"Cookie": self.cookie, "Host": self.server.origin.removeprefix("http://")}
        body = None
        if not path.startswith(("/open/", "//")):
            path = self.server.mount + path
        if form is not None:
            body = form if isinstance(form, bytes) else urlencode(form).encode()
            given |= {"Origin": self.server.origin, "Sec-Fetch-Site": "same-origin"}
        given |= {k.replace("_", "-"): v for k, v in headers.items()}
        link = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        link.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        for key, value in given.items():
            if value is not None:
                link.putheader(key, value)
        if body is not None and "Content_Length" not in headers:
            link.putheader("Content-Length", str(len(body)))
        link.endheaders(body)
        reply = link.getresponse()
        reply.text = reply.read().decode()
        link.close()
        return reply

    def open(self):
        reply = self.ask("GET", self.server.link.removeprefix(self.server.origin))
        self.cookie = reply.headers["Set-Cookie"].split(";")[0]
        return reply

    def get(self, path=f"/page/{NAME}"):
        return self.ask("GET", path)

    def mark(self, item="d1", verdict=OK, **headers):
        form = {"token": self.server.token, "page": NAME, "item": item, "verdict": verdict}
        return self.ask("POST", "/mark", form, **headers)


@pytest.fixture
def server(store, tmp_path):
    add(store, ev(1, title="A <window>"))
    rows = [note(f"Merged {EVIL}"), note("Fix the gate", "open")]
    make(store, tmp_path, now=datetime(2026, 1, 2, 6, 5, 9, tzinfo=UTC), notes={"items": rows})
    s = review.Review(tmp_path)
    thread = threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    yield s
    s.shutdown()
    thread.join()
    s.server_close()


@pytest.fixture
def browser(server):
    b = Browser(server)
    b.open()
    return b


@pytest.fixture
def marked(tmp_path):
    def read():
        m = Marks(tmp_path)
        try:
            return m.on(NAME)
        finally:
            m.close()

    return read


def test_the_link_opens_the_newest_page_and_works_once(server):
    b = Browser(server)
    link = server.link.removeprefix(server.origin)
    reply = b.open()
    assert (reply.status, reply.headers["Location"]) == (303, f"{server.mount}/page/{NAME}")
    assert f"Path={server.mount}/; HttpOnly; SameSite=Strict" in reply.headers["Set-Cookie"]
    assert b.get().status == 200
    again = Browser(server).ask("GET", link)
    assert (again.status, again.headers["Set-Cookie"]) == (403, None)


def test_two_requests_at_once_cannot_both_use_the_link(server):
    """The second waits for the first, whichever asked first."""
    key = server.link.split("/open/")[1]
    with server._once:
        got = []
        threads = [
            threading.Thread(target=lambda: got.append(server.redeem(key))) for _ in range(5)
        ]
        for t in threads:
            t.start()
        assert got == []
    for t in threads:
        t.join()
    assert sorted(got) == [False] * 4 + [True]


def test_nothing_is_served_outside_the_mount(browser):
    """So the cookie, which is only sent below it, never reaches another port's server."""
    reply = browser.ask("GET", f"//page/{NAME}")
    assert reply.status == 404
    assert "gate" not in reply.text


def test_it_listens_on_loopback_only(server):
    assert server.server_address[0] == "127.0.0.1"


@pytest.mark.parametrize("path", ["/", f"/page/{NAME}"])
@pytest.mark.parametrize("cookie", [None, "ypka=x", "bad cookie;;=\\"])
def test_nothing_is_shown_without_the_cookie(server, path, cookie):
    b = Browser(server)
    b.cookie = cookie
    reply = b.get(path)
    assert reply.status == 403
    assert "gate" not in reply.text


def test_each_item_gets_three_buttons_and_text_makes_none(browser):
    page = browser.get().text
    assert page.count(f'action="{browser.server.mount}/mark"') == 2
    assert page.count('name="verdict"') == 6
    assert "<script" not in page
    assert "OK, dealt with" in page
    assert page.count(browser.server.token) == 3


def test_a_mark_is_saved_shown_and_taken_back(browser, marked):
    reply = browser.mark("d2", FOLLOW)
    assert (reply.status, reply.headers["Location"]) == (
        303,
        f"{browser.server.mount}/page/{NAME}#d2",
    )
    assert marked() == {"d2": FOLLOW}
    page = browser.get().text
    assert '<button name="verdict" value="none" aria-pressed="true">Follow up</button>' in page
    assert page.count('aria-pressed="true"') == 1
    browser.mark("d2", "none")
    assert marked() == {}


def test_missed_things_are_counted(browser):
    form = {"token": browser.server.token, "page": NAME, "change": "more"}
    where = browser.ask("POST", "/missed", form).headers["Location"]
    assert where == f"{browser.server.mount}/page/{NAME}#missed"
    assert "should have had: 1." in browser.get().text
    browser.ask("POST", "/missed", form | {"change": "fewer"})
    assert "should have had: 0." in browser.get().text


def test_the_list_names_pages_and_the_score(browser):
    browser.mark("d1", "wrong")
    page = browser.get("/").text
    assert (
        f'<a href="{browser.server.mount}/page/{NAME}">2026-01-02 06:05</a>: 2 items, 1 marked'
        in page
    )
    assert "1 items marked on 1 pages, 1 of them wrong" in page


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Sec_Fetch_Site": "cross-site"},
        {"Sec_Fetch_Site": "same-site"},
        {"Host": "evil.example"},
        {"Host": "localhost:1"},
        {"Host": None},
        {"Cookie": None},
        {"Content_Length": "99999"},
        {"Content_Length": "-1"},
        {"Content_Length": None},
    ],
)
def test_a_request_from_elsewhere_changes_nothing(browser, marked, headers):
    assert browser.mark(**headers).status in (400, 403)
    assert marked() == {}


def test_a_browser_that_sends_no_origin_can_still_mark(browser, marked):
    assert browser.mark(Origin=None, Sec_Fetch_Site=None).status == 303
    assert marked() == {"d1": OK}


@pytest.mark.parametrize(
    "change",
    [
        {"token": ""},
        {"token": "wrong"},
        {"token": "é"},
        {"item": "d99"},
        {"verdict": "maybe"},
        {"page": "2026-01-01-000000"},
        {"page": "../events"},
    ],
)
def test_a_form_that_is_not_the_page_s_changes_nothing(browser, marked, change):
    form = {"token": browser.server.token, "page": NAME, "item": "d1", "verdict": OK} | change
    assert browser.ask("POST", "/mark", form).status in (400, 403, 404)
    assert marked() == {}


@pytest.mark.parametrize("body", [b"", b"\xff\xfe", b"token=a&token=b", b"&".join([b"a=1"] * 20)])
def test_a_broken_form_is_refused(browser, body):
    assert browser.ask("POST", "/mark", body).status == 403


def test_a_get_changes_nothing(browser, marked):
    form = {"token": browser.server.token, "page": NAME, "item": "d1", "verdict": OK}
    assert browser.get(f"/mark?{urlencode(form)}").status == 404
    assert marked() == {}


@pytest.mark.parametrize("path", ["/page/../marks", "/page/2026-01-02-060509.html", "/events.db"])
def test_only_pages_are_served(browser, path):
    assert browser.get(path).status == 404


def test_every_reply_is_kept_out_of_caches_frames_and_the_next_digest(browser):
    replies = [browser.get(), browser.get("/"), browser.get("/x"), browser.ask("PUT", "/")]
    replies.append(Browser(browser.server).get())
    for reply in replies:
        assert reply.headers["Cache-Control"] == "no-store"
        assert "frame-ancestors 'none'" in reply.headers["Content-Security-Policy"]
        assert reply.headers["Server"] == "ypka"
        title = re.search("<title>(.*?)</title>", reply.text)[1]
        assert group([ev(1, title=title)]) == []


def test_the_page_does_not_make_the_browser_hide_its_origin(browser):
    """With no-referrer, a browser sends "Origin: null" with the page's own buttons."""
    reply = browser.get()
    assert reply.headers["Referrer-Policy"] == "same-origin"
    assert "no-referrer" not in reply.text


def test_a_page_whose_file_is_broken_says_so_without_its_words(browser, tmp_path, capfd):
    (tmp_path / f"pages/{NAME}.json").write_text('{"items": ["private words"]}')
    reply = browser.get()
    assert reply.status == 500
    assert "private" not in reply.text + "".join(capfd.readouterr())


def test_a_silent_connection_does_not_hold_up_others(browser):
    idle = http.client.HTTPConnection("127.0.0.1", browser.server.server_port)
    idle.connect()
    assert browser.get().status == 200
    idle.close()


def test_marks_are_owner_only(browser, tmp_path):
    browser.mark()
    assert stat.S_IMODE((tmp_path / "marks.db").stat().st_mode) == 0o600


# the command -----------------------------------------------------------------------------------


@pytest.fixture
def stopped(monkeypatch):
    def stop(self, *_):
        raise KeyboardInterrupt

    monkeypatch.setattr(review.Review, "serve_forever", stop)


def test_the_command_opens_the_browser_and_prints_no_key(tmp_path, monkeypatch, capsys, stopped):
    opened = []
    monkeypatch.setattr(cli, "default_dir", lambda: tmp_path)
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: opened.append(url) or True)
    assert cli.main(["digest", "review"]) == 0
    [url] = opened
    assert "/open/" in url
    assert url.split("/open/")[1] not in capsys.readouterr().out


def test_the_command_prints_the_link_if_no_browser_opens(tmp_path, monkeypatch, capsys, stopped):
    monkeypatch.setattr(cli, "default_dir", lambda: tmp_path)
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: False)
    assert cli.main(["digest", "review"]) == 0
    assert "/open/" in capsys.readouterr().out
