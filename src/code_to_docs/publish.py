"""Publishing generated docs: commit and push, optionally opening a pull request."""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from code_to_docs.config import Mode, Settings
from code_to_docs.errors import PublishError

log = logging.getLogger(__name__)

GITHUB_API_VERSION = "2022-11-28"
MAX_COMMENT_PAGES = 10
"""Stop looking for our comment after this many pages (1000 comments)."""


class Git:
    """Thin wrapper over the git CLI, run inside the workspace."""

    def __init__(self, cwd: Path) -> None:
        self.cwd = cwd

    def run(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        try:
            proc = subprocess.run(
                ["git", *args],
                cwd=self.cwd,
                capture_output=True,
                text=True,
                check=False,
            )
        except FileNotFoundError as exc:
            raise PublishError("git is not installed") from exc
        if check and proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip()
            raise PublishError(f"git {args[0]} failed: {detail}")
        return proc

    def has_staged_changes(self, path: str) -> bool:
        return self.run("diff", "--cached", "--quiet", "--", path, check=False).returncode == 1

    def commit(self, message: str, author_name: str, author_email: str) -> str:
        self.run(
            "-c",
            f"user.name={author_name}",
            "-c",
            f"user.email={author_email}",
            "commit",
            "--no-verify",
            "-m",
            message,
        )
        return self.run("rev-parse", "HEAD").stdout.strip()


@dataclass(frozen=True)
class PullRequest:
    number: int
    url: str
    created: bool


class GitHubClient:
    """The few REST calls needed to open or refresh the docs pull request."""

    def __init__(
        self,
        token: str,
        api_url: str = "https://api.github.com",
        client: httpx.Client | None = None,
    ) -> None:
        self._http = client or httpx.Client(timeout=30.0)
        self._api = api_url.rstrip("/")
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
        }

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = self._http.request(
                method, f"{self._api}{path}", headers=self._headers, **kwargs
            )
        except httpx.HTTPError as exc:
            raise PublishError(f"GitHub API request failed: {exc}") from exc
        if response.is_error:
            message = response.text
            try:
                body = response.json()
                message = body.get("message", message)
                errors = body.get("errors")
                if errors:
                    message += f" ({errors})"
            except ValueError:
                pass
            hint = ""
            if response.status_code == 403:
                hint = " (does the workflow grant `pull-requests: write` and `contents: write`?)"
            raise PublishError(
                f"GitHub API {method} {path} returned {response.status_code}: {message}{hint}"
            )
        return response.json()

    def ensure_pull_request(
        self, repository: str, head: str, base: str, title: str, body: str
    ) -> PullRequest:
        owner = repository.split("/", 1)[0]
        existing = self._request(
            "GET",
            f"/repos/{repository}/pulls",
            params={"head": f"{owner}:{head}", "base": base, "state": "open"},
        )
        if isinstance(existing, list) and existing:
            number = int(existing[0]["number"])
            pr = self._request(
                "PATCH", f"/repos/{repository}/pulls/{number}", json={"title": title, "body": body}
            )
            return PullRequest(number=number, url=str(pr["html_url"]), created=False)
        pr = self._request(
            "POST",
            f"/repos/{repository}/pulls",
            json={"title": title, "head": head, "base": base, "body": body},
        )
        return PullRequest(number=int(pr["number"]), url=str(pr["html_url"]), created=True)

    def upsert_comment(
        self, repository: str, number: int, marker: str, body: str, *, create: bool = True
    ) -> str | None:
        """Update the issue/PR comment containing ``marker``, or post a new one when
        ``create`` is true. Returns the comment URL, or ``None`` if nothing was done.
        One comment per marker keeps re-runs from piling up comments."""
        existing = self._find_comment(repository, number, marker)
        if existing is not None:
            comment = self._request(
                "PATCH", f"/repos/{repository}/issues/comments/{existing}", json={"body": body}
            )
            return str(comment["html_url"])
        if not create:
            return None
        comment = self._request(
            "POST", f"/repos/{repository}/issues/{number}/comments", json={"body": body}
        )
        return str(comment["html_url"])

    def _find_comment(self, repository: str, number: int, marker: str) -> int | None:
        for page in range(1, MAX_COMMENT_PAGES + 1):
            comments = self._request(
                "GET",
                f"/repos/{repository}/issues/{number}/comments",
                params={"per_page": 100, "page": page},
            )
            if not isinstance(comments, list):
                return None
            for comment in comments:
                if marker in str(comment.get("body") or ""):
                    return int(comment["id"])
            if len(comments) < 100:
                return None
        return None


@dataclass(frozen=True)
class PublishResult:
    committed: bool = False
    commit_sha: str | None = None
    branch: str | None = None
    pull_request: PullRequest | None = None


def publish(
    settings: Settings,
    pr_body: str,
    *,
    git: Git | None = None,
    github: GitHubClient | None = None,
) -> PublishResult:
    if not settings.mode.publishes:
        return PublishResult()
    git = git or Git(settings.workspace)
    base = settings.base_branch
    if not base:
        raise PublishError("cannot tell which branch to publish to; set the base-branch input")

    output = settings.output_dir
    if settings.mode is Mode.PR:
        git.run("checkout", "-B", settings.pr_branch)
    git.run("add", "--all", "--", output)
    if not git.has_staged_changes(output):
        log.info("docs are up to date; nothing to publish")
        return PublishResult()

    sha = git.commit(
        settings.commit_message, settings.commit_author_name, settings.commit_author_email
    )

    if settings.mode is Mode.COMMIT:
        _push(git, f"HEAD:refs/heads/{base}")
        return PublishResult(committed=True, commit_sha=sha, branch=base)

    # The PR branch belongs to this action and is rebuilt from the base branch on
    # every run, so a force push is the intended way to update it.
    _push(git, f"+HEAD:refs/heads/{settings.pr_branch}")
    if github is None:
        if not settings.github_token:
            raise PublishError("github-token is required to open a pull request")
        github = GitHubClient(settings.github_token, settings.api_url)
    assert settings.repository is not None  # checked by Settings.validate()
    pr = github.ensure_pull_request(
        settings.repository, settings.pr_branch, base, settings.pr_title, pr_body
    )
    log.info("%s pull request #%d: %s", "opened" if pr.created else "updated", pr.number, pr.url)
    return PublishResult(committed=True, commit_sha=sha, branch=settings.pr_branch, pull_request=pr)


def _push(
    git: Git, refspec: str, remote: str = "origin", attempts: Sequence[int] = (1, 2, 3)
) -> None:
    last: PublishError | None = None
    for attempt in attempts:
        try:
            git.run("push", remote, refspec)
            return
        except PublishError as exc:
            last = exc
            log.warning("push attempt %d failed: %s", attempt, exc)
    assert last is not None
    raise last
