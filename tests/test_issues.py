import json

from chronodrive_mcp.check import Step
from chronodrive_mcp.issues import LABEL, sync_issue


class FakeGitHub:
    def __init__(self, open_issues=()):
        self.issues = {n: {"number": n, "state": "open", "labels": [{"name": LABEL}]} for n in open_issues}
        self.calls = []

    def __call__(self, method, url, headers, body):
        payload = json.loads(body) if body else None
        self.calls.append((method, url, payload))
        assert headers["Authorization"] == "Bearer t0k"
        if method == "GET" and "/issues?" in url:
            return 200, {}, [i for i in self.issues.values() if i["state"] == "open"]
        if method == "POST" and url.endswith("/labels"):
            return 201, {}, {}
        if method == "POST" and url.endswith("/issues"):
            n = max(self.issues, default=0) + 1
            self.issues[n] = {"number": n, "state": "open", "title": payload["title"]}
            return 201, {}, self.issues[n]
        if method == "POST" and url.endswith("/comments"):
            return 201, {}, {}
        if method == "PATCH":
            n = int(url.rsplit("/", 1)[1])
            self.issues[n]["state"] = payload["state"]
            return 200, {}, self.issues[n]
        return 404, {}, {}


FAIL = [Step("configuration du site", True), Step("connexion", False, "Connexion à Chronodrive refusée")]
OK = [Step("configuration du site", True), Step("connexion", True)]
BLOCKED = [Step("configuration du site", False, "Accès bloqué (HTTP 403)", blocked=True)]


def test_failure_opens_issue():
    gh = FakeGitHub()
    assert sync_issue("o/r", "t0k", FAIL, transport=gh) == "opened #1"
    created = next(p for m, u, p in gh.calls if m == "POST" and u.endswith("/issues"))
    assert LABEL in created["labels"] and "connexion" in created["body"]


def test_failure_comments_existing_issue():
    gh = FakeGitHub(open_issues=[7])
    assert sync_issue("o/r", "t0k", FAIL, transport=gh) == "commented #7"
    assert not any(m == "POST" and u.endswith("/issues") for m, u, _ in gh.calls)


def test_success_closes_open_issue():
    gh = FakeGitHub(open_issues=[7])
    assert sync_issue("o/r", "t0k", OK, transport=gh) == "closed #7"
    assert gh.issues[7]["state"] == "closed"


def test_success_without_issue_does_nothing():
    gh = FakeGitHub()
    assert sync_issue("o/r", "t0k", OK, transport=gh) == "nothing to do"
    assert [m for m, _, _ in gh.calls] == ["GET"]


def test_blocked_access_never_opens_issue():
    gh = FakeGitHub()
    assert sync_issue("o/r", "t0k", BLOCKED, transport=gh) == "blocked, no issue"
    assert gh.calls == []
