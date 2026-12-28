"""GitHub on loopback, with made-up repositories."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def pull(number, title="A change", author="ada", draft=False):
    return {"number": number, "title": title, "draft": draft, "user": {"login": author}}


def run(workflow, conclusion="success", at="2026-01-01", number=None, name=None):
    return {
        "id": number or workflow * 10,
        "workflow_id": workflow,
        "event": "push",
        "name": name or f"flow {workflow}",
        "conclusion": conclusion,
        "created_at": f"{at}T00:00:00Z",
    }


def dependabot(number, severity="high", package="left-pad", summary="It runs away"):
    return {
        "number": number,
        "dependency": {"package": {"name": package}},
        "security_advisory": {"severity": severity, "summary": summary},
    }


def scanned(number, level=None, severity="warning", description="A path is not checked"):
    rule = {"severity": severity, "security_severity_level": level, "description": description}
    return {"number": number, "rule": rule}


def leaked(number, kind="Some API Key"):
    return {"number": number, "secret_type_display_name": kind, "secret": "THE-SECRET-ITSELF"}


ALERTS = {
    "dependabot": "dependabot/alerts?state=open&severity=critical,high&per_page=100",
    "code": "code-scanning/alerts?state=open&per_page=100&page=1",
    "secret": "secret-scanning/alerts?state=open&hide_secret=true&per_page=100&page=1",
}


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

    def whole(self, repo, number, sha="c0ffee"):
        """An open pull request with one changed file, no checks and no reviews."""
        at = f"/repos/{repo}/pulls/{number}"
        doc = {"number": number, "title": "A change", "state": "open", "head": {"sha": sha}}
        self.answers[at] = (200, doc | {"changed_files": 1})
        file = {"filename": "a.py", "status": "modified", "changes": 2, "patch": "-a\n+b"}
        self.answers[f"{at}/files?per_page=100&page=1"] = (200, [file])
        for path in (f"{at}/reviews", f"{at}/comments", f"/repos/{repo}/issues/{number}/comments"):
            self.answers[f"{path}?per_page=100&page=1"] = (200, [])
        runs = f"/repos/{repo}/actions/runs?head_sha={sha}&per_page=100&page=1"
        self.answers[runs] = (200, {"workflow_runs": []})

    def quiet(self, repo, branch="main", archived=False):
        """A repository in which nothing needs attention."""
        doc = {"default_branch": branch, "archived": archived}
        self.answers[f"/repos/{repo}"] = (200, doc)
        for event in ("push", "schedule", "workflow_dispatch"):
            self.runs(repo, event=event, branch=branch)
        self.workflows(repo)
        for what in ALERTS:
            self.alerts(repo, what)

    def runs(self, repo, *rows, event="push", branch="main", status=200):
        query = f"branch={branch}&event={event}&status=completed&per_page=100"
        doc = {"workflow_runs": list(rows)}
        self.answers[f"/repos/{repo}/actions/runs?{query}"] = (status, doc)

    def workflows(self, repo, *active, off=()):
        rows = [{"id": n, "state": "active"} for n in active]
        rows += [{"id": n, "state": "deleted"} for n in off]
        path = f"/repos/{repo}/actions/workflows?per_page=100"
        self.answers[path] = (200, {"workflows": rows})

    def alerts(self, repo, what, *rows):
        self.answers[f"/repos/{repo}/{ALERTS[what]}"] = (200, list(rows))

    def refuse(self, repo, what, message, status=403):
        self.answers[f"/repos/{repo}/{ALERTS[what]}"] = (status, {"message": message})

    def paths(self):
        return [path for _, path, _ in self.asked]

    def close(self):
        self._server.shutdown()
        self._server.server_close()
