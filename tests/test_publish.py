"""Publishing against real git repositories (a bare 'origin' in tmp) and a mocked
GitHub REST API."""

from __future__ import annotations

import dataclasses
import json
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest

from code_to_docs.config import Mode, Settings
from code_to_docs.errors import PublishError
from code_to_docs.publish import Git, GitHubClient, PullRequest, publish


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, Path]:
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    git(tmp_path, "init", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", str(origin), str(work))
    git(work, "config", "user.name", "Dev")
    git(work, "config", "user.email", "dev@example.com")
    (work / "app.py").write_text("def f(): ...\n")
    git(work, "add", ".")
    git(work, "commit", "-m", "init")
    git(work, "push", "origin", "main")
    return work, origin


def write_docs(work: Path, text: str = "# docs\n") -> None:
    out = work / "docs/api"
    out.mkdir(parents=True, exist_ok=True)
    (out / "README.md").write_text(text)


def settings(work: Path, **kw: Any) -> Settings:
    base = Settings(
        workspace=work,
        offline=True,
        base_branch="main",
        github_token="ghs_test",
        repository="octo/repo",
    )
    return dataclasses.replace(base, **kw)


class FakeGitHub(GitHubClient):
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, str, str]] = []

    def ensure_pull_request(
        self, repository: str, head: str, base: str, title: str, body: str
    ) -> PullRequest:
        self.calls.append((repository, head, base, title, body))
        return PullRequest(number=7, url="https://github.com/octo/repo/pull/7", created=True)


def test_mode_none_does_nothing(repo: tuple[Path, Path]) -> None:
    work, _ = repo
    write_docs(work)
    result = publish(settings(work, mode=Mode.NONE), "body")
    assert not result.committed
    assert "docs/api" in git(work, "status", "--porcelain", "--untracked-files=all")


def test_commit_mode_pushes_to_base_branch(repo: tuple[Path, Path]) -> None:
    work, origin = repo
    write_docs(work)
    (work / "unrelated.txt").write_text("keep me out of the commit")
    result = publish(settings(work, mode=Mode.COMMIT, commit_message="docs: refresh"), "body")
    assert result.committed and result.branch == "main"
    assert (
        git(origin, "log", "-1", "--format=%s%n%an", "main") == "docs: refresh\ngithub-actions[bot]"
    )
    files = git(origin, "show", "--name-only", "--format=", "main").splitlines()
    assert files == ["docs/api/README.md"]
    assert result.commit_sha == git(origin, "rev-parse", "main")


def test_nothing_to_commit(repo: tuple[Path, Path]) -> None:
    work, origin = repo
    write_docs(work)
    publish(settings(work, mode=Mode.COMMIT), "body")
    head = git(origin, "rev-parse", "main")
    result = publish(settings(work, mode=Mode.COMMIT), "body")
    assert not result.committed
    assert git(origin, "rev-parse", "main") == head


def test_pr_mode_pushes_branch_and_opens_pr(repo: tuple[Path, Path]) -> None:
    work, origin = repo
    write_docs(work)
    github = FakeGitHub()
    result = publish(settings(work, mode=Mode.PR), "the body", github=github)
    assert result.branch == "code-to-docs/update"
    assert result.pull_request is not None and result.pull_request.number == 7
    assert github.calls == [
        ("octo/repo", "code-to-docs/update", "main", "docs: update API reference", "the body")
    ]
    assert git(origin, "show", "code-to-docs/update:docs/api/README.md") == "# docs"
    assert git(origin, "log", "-1", "--format=%s", "main") == "init"  # base untouched


def test_pr_mode_force_updates_branch_on_rerun(repo: tuple[Path, Path]) -> None:
    work, origin = repo
    write_docs(work, "# v1\n")
    publish(settings(work, mode=Mode.PR), "b", github=FakeGitHub())
    # Simulate the next workflow run: a fresh checkout of main with newer docs.
    git(work, "checkout", "main")
    git(work, "reset", "--hard", "origin/main")
    write_docs(work, "# v2\n")
    publish(settings(work, mode=Mode.PR), "b", github=FakeGitHub())
    assert git(origin, "show", "code-to-docs/update:docs/api/README.md") == "# v2"
    assert git(origin, "rev-list", "--count", "code-to-docs/update") == "2"


def test_missing_base_branch(repo: tuple[Path, Path]) -> None:
    work, _ = repo
    with pytest.raises(PublishError, match="base-branch"):
        publish(settings(work, mode=Mode.COMMIT, base_branch=None), "b")


def test_push_failure_is_reported(repo: tuple[Path, Path]) -> None:
    work, _ = repo
    git(work, "remote", "set-url", "origin", str(work.parent / "missing.git"))
    write_docs(work)
    with pytest.raises(PublishError, match="git push failed"):
        publish(settings(work, mode=Mode.COMMIT), "b")


def test_git_wrapper_reports_errors(tmp_path: Path) -> None:
    not_a_repo = tmp_path / "plain"
    not_a_repo.mkdir()
    with pytest.raises(PublishError, match="git status failed"):
        Git(not_a_repo).run("status")
    assert Git(not_a_repo).run("status", check=False).returncode != 0


# -- GitHub REST client --------------------------------------------------------


def github_client(handler: Any) -> tuple[GitHubClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)  # type: ignore[no-any-return]

    client = httpx.Client(transport=httpx.MockTransport(record))
    return GitHubClient("tok", "https://api.github.test", client), seen


def test_creates_pull_request_when_none_open() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=[])
        return httpx.Response(201, json={"number": 3, "html_url": "https://x/pull/3"})

    client, seen = github_client(handler)
    pr = client.ensure_pull_request("octo/repo", "docs", "main", "T", "B")
    assert pr == PullRequest(number=3, url="https://x/pull/3", created=True)
    get, post = seen
    assert get.url.path == "/repos/octo/repo/pulls"
    assert dict(get.url.params) == {"head": "octo:docs", "base": "main", "state": "open"}
    assert get.headers["authorization"] == "Bearer tok"
    assert get.headers["x-github-api-version"] == "2022-11-28"
    assert json.loads(post.content) == {"title": "T", "head": "docs", "base": "main", "body": "B"}


def test_updates_existing_pull_request() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=[{"number": 9}])
        return httpx.Response(200, json={"number": 9, "html_url": "https://x/pull/9"})

    client, seen = github_client(handler)
    pr = client.ensure_pull_request("octo/repo", "docs", "main", "T", "B")
    assert pr.created is False and pr.number == 9
    assert seen[1].method == "PATCH"
    assert seen[1].url.path == "/repos/octo/repo/pulls/9"


def test_permission_error_has_hint() -> None:
    client, _ = github_client(
        lambda r: httpx.Response(403, json={"message": "Resource not accessible by integration"})
    )
    with pytest.raises(PublishError, match="pull-requests: write"):
        client.ensure_pull_request("octo/repo", "docs", "main", "T", "B")


def test_validation_error_details() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=[])
        return httpx.Response(
            422, json={"message": "Validation Failed", "errors": [{"message": "No commits"}]}
        )

    client, _ = github_client(handler)
    with pytest.raises(PublishError, match=r"422: Validation Failed.*No commits"):
        client.ensure_pull_request("octo/repo", "docs", "main", "T", "B")


def test_network_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    client, _ = github_client(handler)
    with pytest.raises(PublishError, match="request failed"):
        client.ensure_pull_request("octo/repo", "docs", "main", "T", "B")


def test_non_json_error_body() -> None:
    client, _ = github_client(lambda r: httpx.Response(502, text="Bad gateway"))
    with pytest.raises(PublishError, match="502: Bad gateway"):
        client.ensure_pull_request("octo/repo", "docs", "main", "T", "B")
