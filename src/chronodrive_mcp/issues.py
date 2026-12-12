"""Keep one GitHub issue in step with the contract check: open (or comment) on failure, close when green again.
A blocked network (403/429) is never reported as a change of the site."""
import json
import urllib.error
import urllib.request

from chronodrive_mcp.check import Step, report

LABEL = "site-change"
API = "https://api.github.com"
TITLE = "Vérification hebdomadaire : le site Chronodrive a changé"


def github_transport(method: str, url: str, headers: dict, body: bytes | None):
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return r.status, dict(r.headers), json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), None


def sync_issue(repo: str, token: str, steps: list[Step], transport=github_transport, run_url: str = "") -> str:
    failed = [s for s in steps if not s.ok]
    if failed and all(s.blocked for s in failed):
        return "blocked, no issue"
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "chronodrive-mcp-check",
               "Content-Type": "application/json"}

    def api(method, path, payload=None):
        status, _, data = transport(method, f"{API}/repos/{repo}{path}", headers,
                                    json.dumps(payload).encode() if payload is not None else None)
        if status >= 400 and not (method == "POST" and path == "/labels" and status == 422):
            raise RuntimeError(f"GitHub {method} {path}: HTTP {status}")
        return data

    open_issues = api("GET", f"/issues?state=open&labels={LABEL}&per_page=10") or []
    number = open_issues[0]["number"] if open_issues else None
    if not failed:
        if number is None:
            return "nothing to do"
        api("POST", f"/issues/{number}/comments", {"body": "La vérification repasse au vert."})
        api("PATCH", f"/issues/{number}", {"state": "closed"})
        return f"closed #{number}"
    body = report(steps) + (f"\n[Exécution]({run_url})\n" if run_url else "")
    if number is not None:
        api("POST", f"/issues/{number}/comments", {"body": body})
        return f"commented #{number}"
    api("POST", "/labels", {"name": LABEL, "color": "D93F0B", "description": "Chronodrive a changé"})
    created = api("POST", "/issues", {"title": TITLE, "body": body, "labels": [LABEL]})
    return f"opened #{created['number']}"
