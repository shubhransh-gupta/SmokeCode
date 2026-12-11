"""
GitHub REST API client for Smoke Code PR Reviews and interactive /smoke commands.
"""

import os
import re
from typing import Any, Dict, List, Optional, Tuple
import requests

from .github_app import get_installation_token
from .reviewer import ReviewFinding, SUMMARY_MARKER


def parse_smoke_command(comment_body: str) -> Optional[Tuple[str, str]]:
    """
    Parse interactive commands like `/smoke review`, `/smoke fix`, `/smoke test`,
    `/smoke explain ...`, `/smoke learn ...`, or `@smoke-code ...`.
    Returns (command, arg_text) or None.
    """
    if not comment_body:
        return None
    m = re.search(r"(?:^|\s)(?:/smoke|@smoke-code)\s+([a-zA-Z_-]+)(?:\s+(.*))?", comment_body, re.IGNORECASE | re.DOTALL)
    if not m:
        return None
    cmd = m.group(1).lower()
    arg = (m.group(2) or "").strip()
    return cmd, arg


class GitHubPRClient:
    """Lightweight GitHub REST API v3 client for Pull Request automation."""

    def __init__(
        self,
        token: Optional[str] = None,
        api_url: str = "https://api.github.com",
        repo: Optional[str] = None,
        installation_id: Optional[int] = None,
    ):
        self.api_url = api_url.rstrip("/")
        resolved_token = token or os.getenv("SMOKECODE_GITHUB_TOKEN")
        if not resolved_token and os.getenv("SMOKECODE_APP_ID") and os.getenv("SMOKECODE_APP_PRIVATE_KEY"):
            if repo or installation_id:
                resolved_token = get_installation_token(
                    installation_id=installation_id,
                    repo=repo,
                    api_url=self.api_url,
                )
        self.token = resolved_token or os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")
        if not self.token:
            raise ValueError(
                "GitHub authentication required: set SMOKECODE_APP_ID + SMOKECODE_APP_PRIVATE_KEY, "
                "SMOKECODE_GITHUB_TOKEN, or GITHUB_TOKEN."
            )
        self.headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def get_pr(self, repo: str, pr_number: int) -> Dict[str, Any]:
        resp = requests.get(
            f"{self.api_url}/repos/{repo}/pulls/{pr_number}",
            headers=self.headers,
            timeout=30,
        )
        resp.raise_for_status()
        return resp.json()

    def get_pr_diff(self, repo: str, pr_number: int) -> str:
        headers = {**self.headers, "Accept": "application/vnd.github.v3.diff"}
        resp = requests.get(
            f"{self.api_url}/repos/{repo}/pulls/{pr_number}",
            headers=headers,
            timeout=30,
        )
        resp.raise_for_status()
        return resp.text

    def list_review_comments(self, repo: str, pr_number: int) -> List[Dict[str, Any]]:
        resp = requests.get(
            f"{self.api_url}/repos/{repo}/pulls/{pr_number}/comments",
            headers=self.headers,
            params={"per_page": 100},
            timeout=30,
        )
        resp.raise_for_status()
        return resp.json()

    def list_issue_comments(self, repo: str, pr_number: int) -> List[Dict[str, Any]]:
        resp = requests.get(
            f"{self.api_url}/repos/{repo}/issues/{pr_number}/comments",
            headers=self.headers,
            params={"per_page": 100},
            timeout=30,
        )
        resp.raise_for_status()
        return resp.json()

    def upsert_summary_comment(self, repo: str, pr_number: int, body: str) -> Dict[str, Any]:
        """Update existing Smoke Code summary comment if found, else create a new one."""
        comments = self.list_issue_comments(repo, pr_number)
        for c in comments:
            if SUMMARY_MARKER in (c.get("body") or ""):
                cid = c["id"]
                resp = requests.patch(
                    f"{self.api_url}/repos/{repo}/issues/comments/{cid}",
                    headers=self.headers,
                    json={"body": body},
                    timeout=30,
                )
                resp.raise_for_status()
                return resp.json()

        return self.post_issue_comment(repo, pr_number, body)

    def post_issue_comment(self, repo: str, pr_number: int, body: str) -> Dict[str, Any]:
        resp = requests.post(
            f"{self.api_url}/repos/{repo}/issues/{pr_number}/comments",
            headers=self.headers,
            json={"body": body},
            timeout=30,
        )
        resp.raise_for_status()
        return resp.json()

    def get_issue(self, repo: str, issue_number: int) -> Dict[str, Any]:
        resp = requests.get(
            f"{self.api_url}/repos/{repo}/issues/{issue_number}",
            headers=self.headers,
            timeout=20,
        )
        resp.raise_for_status()
        return resp.json()

    def reply_to_review_comment(
        self,
        repo: str,
        pr_number: int,
        comment_id: int,
        body: str,
    ) -> Dict[str, Any]:
        """Post a threaded reply to an existing inline PR review comment."""
        resp = requests.post(
            f"{self.api_url}/repos/{repo}/pulls/{pr_number}/comments/{comment_id}/replies",
            headers=self.headers,
            json={"body": body},
            timeout=30,
        )
        resp.raise_for_status()
        return resp.json()

    def create_check_run(
        self,
        repo: str,
        head_sha: str,
        conclusion: str,
        title: str,
        summary: str,
        name: str = "Smoke Code AI Review",
    ) -> Optional[Dict[str, Any]]:
        """Create a GitHub Check Run (requires checks:write permission)."""
        resp = requests.post(
            f"{self.api_url}/repos/{repo}/check-runs",
            headers=self.headers,
            json={
                "name": name,
                "head_sha": head_sha,
                "status": "completed",
                "conclusion": conclusion,
                "output": {"title": title, "summary": summary[:60000]},
            },
            timeout=20,
        )
        if resp.status_code in (403, 404, 422):
            return None
        resp.raise_for_status()
        return resp.json()

    def post_inline_review(
        self,
        repo: str,
        pr_number: int,
        commit_id: str,
        findings: List[ReviewFinding],
        review_body: str = "🥷💨 **Smoke Code** inline review & suggestions:",
    ) -> Optional[Dict[str, Any]]:
        """Post inline review comments with committable suggestion blocks."""
        if not findings:
            return None

        comments_payload = [
            {
                "path": f.file,
                "line": f.line,
                "side": "RIGHT",
                "body": f.to_github_comment_body(),
            }
            for f in findings[:30]
        ]

        payload = {
            "commit_id": commit_id,
            "body": review_body,
            "event": "COMMENT",
            "comments": comments_payload,
        }
        resp = requests.post(
            f"{self.api_url}/repos/{repo}/pulls/{pr_number}/reviews",
            headers=self.headers,
            json=payload,
            timeout=30,
        )
        if resp.status_code == 422:
            # Fallback: post individually and skip any line GitHub rejects
            posted = 0
            for c in comments_payload:
                r = requests.post(
                    f"{self.api_url}/repos/{repo}/pulls/{pr_number}/comments",
                    headers=self.headers,
                    json={**c, "commit_id": commit_id},
                    timeout=20,
                )
                if r.status_code in (200, 201):
                    posted += 1
            return {"fallback_posted": posted}

        resp.raise_for_status()
        return resp.json()
