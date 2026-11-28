from __future__ import annotations

from code_to_docs.pipeline import RunResult
from code_to_docs.publish import PublishResult, PullRequest
from code_to_docs.report import pr_body, step_summary


def test_pr_body_lists_changes_and_failures() -> None:
    result = RunResult(
        generated=[f"m{i}.py" for i in range(55)],
        reused=["a.py"],
        removed=["docs/api/old.py.md"],
        failed={"bad.py": "rate limited"},
    )
    body = pr_body(result, "docs/api", sha="abc123")
    assert "`docs/api/`" in body
    assert "Source commit: abc123" in body
    assert "Regenerated: **55**" in body
    assert "Failed: **1** (previous docs kept)" in body
    assert "- `m0.py`" in body and "…and 5 more" in body
    assert "- `bad.py`: rate limited" in body


def test_step_summary_variants() -> None:
    result = RunResult(generated=["a.py"], written=["docs/api/a.py.md"])
    pr = PullRequest(number=4, url="https://x/pull/4", created=False)
    assert "Updated pull request #4: https://x/pull/4" in step_summary(
        result, PublishResult(committed=True, pull_request=pr)
    )
    assert "Committed abc to `main`." in step_summary(
        result, PublishResult(committed=True, commit_sha="abc", branch="main")
    )
    assert "mode: none" in step_summary(result, PublishResult())
    assert "up to date" in step_summary(RunResult(), PublishResult())
