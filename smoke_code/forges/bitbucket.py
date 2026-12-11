"""
Bitbucket Cloud ForgeProvider implementation (REST API 2.0).
"""

import os
from typing import Any, Dict, List, Optional
import requests

from ..reviewer import SUMMARY_MARKER
from .base import ForgeProvider, PRMetadata


class BitbucketForge(ForgeProvider):
    name = "bitbucket"

    def __init__(self, token: Optional[str] = None, api_url: str = "https://api.bitbucket.org/2.0"):
        self.token = token or os.getenv("BITBUCKET_TOKEN")
        if not self.token:
            raise ValueError("BITBUCKET_TOKEN is required for Bitbucket operations.")
        self.api_url = api_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}

    def get_pr(self, repo: str, pr_id: int) -> PRMetadata:
        resp = requests.get(
            f"{self.api_url}/repositories/{repo}/pullrequests/{pr_id}",
            headers=self.headers,
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        src = (data.get("source") or {})
        dst = (data.get("destination") or {})
        return PRMetadata(
            id=pr_id,
            title=data.get("title") or "",
            body=data.get("description") or "",
            head_sha=((src.get("commit") or {}).get("hash")) or "",
            base_ref=((dst.get("branch") or {}).get("name")) or "",
            head_ref=((src.get("branch") or {}).get("name")) or "",
            raw=data,
        )

    def get_diff(self, repo: str, pr_id: int) -> str:
        resp = requests.get(
            f"{self.api_url}/repositories/{repo}/pullrequests/{pr_id}/diff",
            headers=self.headers,
            timeout=30,
        )
        resp.raise_for_status()
        return resp.text

    def list_inline_comments(self, repo: str, pr_id: int) -> List[Dict[str, Any]]:
        resp = requests.get(
            f"{self.api_url}/repositories/{repo}/pullrequests/{pr_id}/comments",
            headers=self.headers,
            timeout=30,
        )
        resp.raise_for_status()
        out: List[Dict[str, Any]] = []
        for c in resp.json().get("values") or []:
            inl = c.get("inline") or {}
            if inl.get("path") and inl.get("to"):
                out.append({"path": inl["path"], "line": inl["to"]})
        return out

    def upsert_summary(self, repo: str, pr_id: int, body: str) -> Dict[str, Any]:
        url = f"{self.api_url}/repositories/{repo}/pullrequests/{pr_id}/comments"
        resp = requests.get(url, headers=self.headers, timeout=30)
        resp.raise_for_status()
        for c in resp.json().get("values") or []:
            raw_body = ((c.get("content") or {}).get("raw")) or ""
            if SUMMARY_MARKER in raw_body:
                cid = c["id"]
                upd = requests.put(f"{url}/{cid}", headers=self.headers, json={"content": {"raw": body}}, timeout=30)
                upd.raise_for_status()
                return upd.json()
        crt = requests.post(url, headers=self.headers, json={"content": {"raw": body}}, timeout=30)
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
        url = f"{self.api_url}/repositories/{repo}/pullrequests/{pr_id}/comments"
        posted = 0
        for f in findings[:25]:
            payload = {
                "content": {"raw": f.to_github_comment_body()},
                "inline": {"path": f.file, "to": f.line},
            }
            r = requests.post(url, headers=self.headers, json=payload, timeout=20)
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
        state = "SUCCESSFUL" if conclusion == "success" else "FAILED"
        resp = requests.post(
            f"{self.api_url}/repositories/{repo}/commit/{head_sha}/statuses/build",
            headers=self.headers,
            json={"state": state, "key": "smoke-code", "name": "Smoke Code AI Review", "description": title[:250]},
            timeout=20,
        )
        if resp.status_code in (403, 404):
            return None
        resp.raise_for_status()
        return resp.json()
