"""
GitHub ForgeProvider implementation.
"""

from typing import Any, Dict, List, Optional

from ..github_client import GitHubPRClient
from .base import ForgeProvider, PRMetadata


class GitHubForge(ForgeProvider):
    name = "github"

    def __init__(self, token: Optional[str] = None, api_url: str = "https://api.github.com"):
        self.client = GitHubPRClient(token=token, api_url=api_url)

    def get_pr(self, repo: str, pr_id: int) -> PRMetadata:
        data = self.client.get_pr(repo, pr_id)
        return PRMetadata(
            id=pr_id,
            title=data.get("title") or "",
            body=data.get("body") or "",
            head_sha=(data.get("head") or {}).get("sha") or "",
            base_ref=(data.get("base") or {}).get("ref") or "",
            head_ref=(data.get("head") or {}).get("ref") or "",
            raw=data,
        )

    def get_diff(self, repo: str, pr_id: int) -> str:
        return self.client.get_pr_diff(repo, pr_id)

    def list_inline_comments(self, repo: str, pr_id: int) -> List[Dict[str, Any]]:
        return self.client.list_review_comments(repo, pr_id)

    def upsert_summary(self, repo: str, pr_id: int, body: str) -> Dict[str, Any]:
        return self.client.upsert_summary_comment(repo, pr_id, body)

    def post_inline_comments(
        self,
        repo: str,
        pr_id: int,
        head_sha: str,
        findings: list,
    ) -> Optional[Dict[str, Any]]:
        return self.client.post_inline_review(repo, pr_id, head_sha, findings)

    def set_commit_status(
        self,
        repo: str,
        head_sha: str,
        conclusion: str,
        title: str,
        summary: str,
    ) -> Optional[Dict[str, Any]]:
        return self.client.create_check_run(repo, head_sha, conclusion=conclusion, title=title, summary=summary)

    def get_issue(self, repo: str, issue_id: int) -> Optional[Dict[str, Any]]:
        return self.client.get_issue(repo, issue_id)
