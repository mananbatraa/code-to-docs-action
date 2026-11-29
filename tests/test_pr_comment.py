"""mode: check with pr-comment: one sticky comment on the pull request."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from code_to_docs import cli
from code_to_docs.cli import _comment_on_pull_request
from code_to_docs.config import Mode, Settings
from code_to_docs.pipeline import RunResult
from code_to_docs.publish import MAX_COMMENT_PAGES, GitHubClient
from code_to_docs.report import CHECK_COMMENT_MARKER, check_comment

STALE = RunResult(reused=["a.py"], outdated=["web/util.js"], written=["docs/api/web/util.js.md"])
FRESH = RunResult(reused=["a.py", "web/util.js"])


class FakeGitHub:
    """In-memory issue comments behind a MockTransport."""

    def __init__(self, comments: list[dict[str, Any]] | None = None, status: int = 200) -> None:
        self.comments = comments or []
        self.status = status
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, json={"message": "Resource not accessible"})
        if request.method == "GET":
            page = int(request.url.params["page"])
            per = int(request.url.params["per_page"])
            return httpx.Response(200, json=self.comments[(page - 1) * per : page * per])
        body = json.loads(request.content)["body"]
        if request.method == "POST":
            comment = {"id": 1000 + len(self.comments), "body": body}
            self.comments.append(comment)
        else:
            comment_id = int(request.url.path.rsplit("/", 1)[1])
            comment = next(c for c in self.comments if c["id"] == comment_id)
            comment["body"] = body
        return httpx.Response(200, json={**comment, "html_url": f"https://x/c/{comment['id']}"})

    def client(self) -> GitHubClient:
        http = httpx.Client(transport=httpx.MockTransport(self))
        return GitHubClient("tok", "https://api.github.test", http)


def settings(**kw: Any) -> Settings:
    base: dict[str, Any] = {
        "offline": True,
        "mode": Mode.CHECK,
        "pr_comment": True,
        "pr_number": 7,
        "repository": "octo/repo",
        "github_token": "tok",
    }
    return Settings(**(base | kw))


def test_comment_body_lists_stale_files_with_marker() -> None:
    body = check_comment(STALE, "docs/api")
    assert body.startswith(CHECK_COMMENT_MARKER)
    assert "out of date" in body
    assert "`web/util.js`" in body
    assert "`docs/api`" in body
    fresh = check_comment(FRESH, "docs/api")
    assert "up to date" in fresh and "regenerate" not in fresh


def test_stale_docs_post_a_comment() -> None:
    gh = FakeGitHub()
    _comment_on_pull_request(settings(), STALE, gh.client())
    (comment,) = gh.comments
    assert CHECK_COMMENT_MARKER in comment["body"]
    post = gh.requests[-1]
    assert post.method == "POST"
    assert post.url.path == "/repos/octo/repo/issues/7/comments"


def test_rerun_edits_the_same_comment() -> None:
    gh = FakeGitHub([{"id": 1, "body": "unrelated review chatter"}])
    _comment_on_pull_request(settings(), STALE, gh.client())
    _comment_on_pull_request(settings(), STALE, gh.client())
    assert len(gh.comments) == 2  # the unrelated one + ours, not a duplicate
    assert gh.requests[-1].method == "PATCH"


def test_fixed_docs_update_the_comment_to_up_to_date() -> None:
    gh = FakeGitHub()
    _comment_on_pull_request(settings(), STALE, gh.client())
    _comment_on_pull_request(settings(), FRESH, gh.client())
    (comment,) = gh.comments
    assert "up to date" in comment["body"]


def test_fresh_docs_without_a_comment_stay_quiet() -> None:
    gh = FakeGitHub()
    _comment_on_pull_request(settings(), FRESH, gh.client())
    assert gh.comments == []
    assert all(r.method == "GET" for r in gh.requests)


def test_marker_found_on_a_later_page() -> None:
    others = [{"id": i, "body": "x"} for i in range(150)]
    gh = FakeGitHub([*others, {"id": 999, "body": f"{CHECK_COMMENT_MARKER}\nold"}])
    _comment_on_pull_request(settings(), STALE, gh.client())
    assert gh.requests[-1].method == "PATCH"
    assert gh.requests[-1].url.path.endswith("/comments/999")


def test_comment_search_is_bounded() -> None:
    gh = FakeGitHub([{"id": i, "body": "x"} for i in range(100 * (MAX_COMMENT_PAGES + 2))])
    _comment_on_pull_request(settings(), STALE, gh.client())
    gets = [r for r in gh.requests if r.method == "GET"]
    assert len(gets) == MAX_COMMENT_PAGES
    assert gh.requests[-1].method == "POST"


def test_forbidden_token_only_warns(caplog: pytest.LogCaptureFixture) -> None:
    gh = FakeGitHub(status=403)
    _comment_on_pull_request(settings(), STALE, gh.client())  # does not raise
    assert "could not comment on the pull request" in caplog.text
    assert "pull-requests: write" in caplog.text


@pytest.mark.parametrize(
    "overrides",
    [{"pr_number": None}, {"repository": None}, {"github_token": None}],
)
def test_missing_context_posts_nothing(overrides: dict[str, Any]) -> None:
    gh = FakeGitHub()
    _comment_on_pull_request(settings(**overrides), STALE, gh.client())
    assert gh.requests == []


def test_cli_check_posts_comment(monkeypatch: pytest.MonkeyPatch) -> None:
    """The check command calls the comment step only when pr-comment is on."""
    calls: list[Settings] = []
    fake: Callable[..., None] = lambda s, r, client=None: calls.append(s)  # noqa: E731
    monkeypatch.setattr(cli, "_comment_on_pull_request", fake)
    cli._check(settings(), STALE, {})
    cli._check(settings(pr_comment=False), STALE, {})
    assert len(calls) == 1
