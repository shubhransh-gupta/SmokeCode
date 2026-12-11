"""
Platform-agnostic Git Forge abstraction for Smoke Code.
Supports GitHub, GitLab, Bitbucket, and auto-detection from CI environment variables.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Dict, List, Optional


@dataclass
class PRMetadata:
    id: int
    title: str
    body: str
    head_sha: str
    base_ref: str = ""
    head_ref: str = ""
    raw: Dict[str, Any] = None


class ForgeProvider(ABC):
    """Unified interface for GitHub PRs, GitLab MRs, and Bitbucket PRs."""

    name: str = "unknown"

    @abstractmethod
    def get_pr(self, repo: str, pr_id: int) -> PRMetadata:
        ...

    @abstractmethod
    def get_diff(self, repo: str, pr_id: int) -> str:
        ...

    @abstractmethod
    def list_inline_comments(self, repo: str, pr_id: int) -> List[Dict[str, Any]]:
        ...

    @abstractmethod
    def upsert_summary(self, repo: str, pr_id: int, body: str) -> Dict[str, Any]:
        ...

    @abstractmethod
    def post_inline_comments(
        self,
        repo: str,
        pr_id: int,
        head_sha: str,
        findings: list,
    ) -> Optional[Dict[str, Any]]:
        ...

    @abstractmethod
    def set_commit_status(
        self,
        repo: str,
        head_sha: str,
        conclusion: str,
        title: str,
        summary: str,
    ) -> Optional[Dict[str, Any]]:
        ...

    def get_issue(self, repo: str, issue_id: int) -> Optional[Dict[str, Any]]:
        return None
