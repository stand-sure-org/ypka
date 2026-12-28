"""GitHub on loopback, with made-up repositories."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def pull(number, title="A change", author="ada", draft=False):
    return {"number": number, "title": title, "draft": draft, "user": {"login": author}}


class FakeGitHub:
    """``answers`` maps a path to (status, document). ``asked`` holds every request."""

    def __init__(self):
        self.answers = {}
        self.asked = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                fake.asked.append((self.command, self.path, self.headers["Authorization"]))
                status, doc = fake.answers.get(self.path, (404, {}))
                self.send_response(status)
                if status == 301:
                    self.send_header("Location", f"{fake.base}/moved")
                self.end_headers()
                self.wfile.write(json.dumps(doc).encode())

            do_POST = do_PATCH = do_PUT = do_DELETE = do_GET

            def log_message(self, *args):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, args=(0.01,), daemon=True).start()

    def issue(self, repo, number, status=200, **doc):
        self.answers[f"/repos/{repo}/issues/{number}"] = (status, {"title": "A change", **doc})

    def pulls(self, repo, *rows, page=1, status=200):
        path = f"/repos/{repo}/pulls?state=open&per_page=100&page={page}"
        self.answers[path] = (status, list(rows))

    def paths(self):
        return [path for _, path, _ in self.asked]

    def close(self):
        self._server.shutdown()
        self._server.server_close()
