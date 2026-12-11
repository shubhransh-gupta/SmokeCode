"""
GitLab ForgeProvider implementation (REST API v4).
Supports GitLab.com and self-hosted GitLab instances via CI_API_V4_URL.
"""

import os
from typing import Any, Dict, List, Optional
from urllib.parse import quote_plus
import requests

from ..reviewer import SUMMARY_MARKER
from .base import ForgeProvider, PRMetadata


class GitLabForge(ForgeProvider):
    name = "gitlab"

    def __init__(self, token: Optional[str] = None, api_url: Optional[str] = None):
        self.token = token or os.getenv("GITLAB_TOKEN") or os.getenv("CI_JOB_TOKEN")
        if not self.token:
            raise ValueError("GITLAB_TOKEN (or CI_JOB_TOKEN) is required for GitLab operations.")
        self.api_url = (api_url or os.getenv("CI_API_V4_URL") or "https://gitlab.com/api/v4").rstrip("/")
        self.headers = {"PRIVATE-TOKEN": self.token}

    @staticmethod
    def _enc(repo: str) -> str:
        return quote_plus(repo)

    def get_pr(self, repo: str, pr_id: int) -> PRMetadata:
        resp = requests.get(
            f"{self.api_url}/projects/{self._enc(repo)}/merge_requests/{pr_id}",
            headers=self.headers,
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        diff_refs = data.get("diff_refs") or {}
        return PRMetadata(
            id=pr_id,
            title=data.get("title") or "",
            body=data.get("description") or "",
            head_sha=diff_refs.get("head_sha") or data.get("sha") or "",
            base_ref=data.get("target_branch") or "",
            head_ref=data.get("source_branch") or "",
            raw=data,
        )

    def get_diff(self, repo: str, pr_id: int) -> str:
        """Fetch MR changes and synthesize a standard unified diff string."""
        resp = requests.get(
            f"{self.api_url}/projects/{self._enc(repo)}/merge_requests/{pr_id}/changes",
            headers=self.headers,
            timeout=30,
        )
        resp.raise_for_status()
        changes = resp.json().get("changes") or []
        chunks: List[str] = []
        for ch in changes:
            old_p = ch.get("old_path", "")
            new_p = ch.get("new_path", old_p)
            diff_body = ch.get("diff") or ""
            if not diff_body:
                continue
            chunks.append(f"diff --git a/{old_p} b/{new_p}\n--- a/{old_p}\n+++ b/{new_p}\n{diff_body}")
        return "\n".join(chunks)

    def list_inline_comments(self, repo: str, pr_id: int) -> List[Dict[str, Any]]:
        resp = requests.get(
            f"{self.api_url}/projects/{self._enc(repo)}/merge_requests/{pr_id}/discussions",
            headers=self.headers,
            params={"per_page": 100},
            timeout=30,
        )
        resp.raise_for_status()
        out: List[Dict[str, Any]] = []
        for disc in resp.json():
            for note in disc.get("notes") or []:
                pos = note.get("position") or {}
                if pos.get("new_path") and pos.get("new_line"):
                    out.append({"path": pos["new_path"], "line": pos["new_line"]})
        return out

    def upsert_summary(self, repo: str, pr_id: int, body: str) -> Dict[str, Any]:
        notes_url = f"{self.api_url}/projects/{self._enc(repo)}/merge_requests/{pr_id}/notes"
        resp = requests.get(notes_url, headers=self.headers, params={"per_page": 100}, timeout=30)
        resp.raise_for_status()
        for note in resp.json():
            if SUMMARY_MARKER in (note.get("body") or ""):
                nid = note["id"]
                upd = requests.put(f"{notes_url}/{nid}", headers=self.headers, json={"body": body}, timeout=30)
                upd.raise_for_status()
                return upd.json()
        crt = requests.post(notes_url, headers=self.headers, json={"body": body}, timeout=30)
        crt.raise_for_status()
        return crt.json()

    def post_inline_comments(
        self,
        repo: str,
        pr_id: int,
        head_sha: str,
        findings: list,
    ) -> Optional[Dict[str, Any]]:
        if not findings:
            return None
        mr = self.get_pr(repo, pr_id).raw or {}
        diff_refs = mr.get("diff_refs") or {}
        base_sha = diff_refs.get("base_sha") or head_sha
        start_sha = diff_refs.get("start_sha") or base_sha
        disc_url = f"{self.api_url}/projects/{self._enc(repo)}/merge_requests/{pr_id}/discussions"
        posted = 0
        for f in findings[:25]:
            payload = {
                "body": f.to_github_comment_body(),
                "position": {
                    "position_type": "text",
                    "base_sha": base_sha,
                    "start_sha": start_sha,
                    "head_sha": head_sha,
                    "old_path": f.file,
                    "new_path": f.file,
                    "new_line": f.line,
                },
            }
            r = requests.post(disc_url, headers=self.headers, json=payload, timeout=20)
            if r.status_code in (200, 201):
                posted += 1
        return {"posted": posted}

    def set_commit_status(
        self,
        repo: str,
        head_sha: str,
        conclusion: str,
        title: str,
        summary: str,
    ) -> Optional[Dict[str, Any]]:
        state = "success" if conclusion == "success" else "failed"
        resp = requests.post(
            f"{self.api_url}/projects/{self._enc(repo)}/statuses/{head_sha}",
            headers=self.headers,
            json={"state": state, "name": "Smoke Code AI Review", "description": title[:140]},
            timeout=20,
        )
        if resp.status_code in (403, 404):
            return None
        resp.raise_for_status()
        return resp.json()
