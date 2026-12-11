"""
GitHub App / Webhook Server for Smoke Code.
Handles pull_request, issue_comment, and pull_request_review_comment webhooks
with HMAC-SHA256 signature verification.
"""

import hashlib
import hmac
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional

from .config import SmokeConfig
from .github_client import GitHubPRClient, parse_smoke_command
from .issue_checker import extract_linked_issue_numbers
from .reviewer import CodeReviewer
from .smokecode_config import LearningsStore, SmokeCodeRepoConfig
from .test_gen import AutoTestGenerator


def verify_github_signature(payload_body: bytes, signature_header: Optional[str], secret: str) -> bool:
    """Verify X-Hub-Signature-256 header against webhook secret."""
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), payload_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header)


def handle_webhook_event(
    event_type: str,
    payload: Dict[str, Any],
    config: SmokeConfig,
    gh: Optional[GitHubPRClient] = None,
) -> Dict[str, Any]:
    """Process a single GitHub webhook event and return an action summary dict."""
    repo_slug = (payload.get("repository") or {}).get("full_name")
    if not repo_slug:
        return {"status": "ignored", "reason": "missing repository.full_name"}
    inst_id = (payload.get("installation") or {}).get("id")
    gh_client = gh or GitHubPRClient(repo=repo_slug, installation_id=int(inst_id) if inst_id else None)

    if event_type == "pull_request":
        action = payload.get("action")
        if action not in ("opened", "synchronize", "reopened"):
            return {"status": "ignored", "reason": f"pr action {action}"}
        pr = payload.get("pull_request") or {}
        pr_number = int(pr["number"])
        pr_title = pr.get("title") or ""
        pr_body = pr.get("body") or ""
        head_sha = (pr.get("head") or {}).get("sha") or ""

        repo_cfg = SmokeCodeRepoConfig.load(config.target_repo_dir)
        if not repo_cfg.reviews.auto_review.enabled:
            return {"status": "skipped", "reason": "auto_review disabled"}
        if any(kw.lower() in pr_title.lower() for kw in repo_cfg.reviews.auto_review.ignore_title_keywords):
            return {"status": "skipped", "reason": "ignored title keyword"}

        diff_text = gh_client.get_pr_diff(repo_slug, pr_number)
        existing = gh_client.list_review_comments(repo_slug, pr_number)
        linked_nums = extract_linked_issue_numbers(f"{pr_title}\n{pr_body}")
        linked_issues = []
        for num in linked_nums[:3]:
            try:
                linked_issues.append(gh_client.get_issue(repo_slug, num))
            except Exception:
                pass

        reviewer = CodeReviewer(config=config, repo_config=repo_cfg)
        report = reviewer.review_diff(
            diff_text=diff_text,
            pr_title=pr_title,
            pr_body=pr_body,
            existing_comments=existing,
            linked_issues=linked_issues,
        )
        gh_client.upsert_summary_comment(repo_slug, pr_number, report.to_markdown())
        if head_sha and report.findings:
            gh_client.post_inline_review(repo_slug, pr_number, head_sha, report.findings)
        if head_sha:
            crit_count = sum(1 for f in report.findings if f.severity == "critical")
            conclusion = "action_required" if crit_count > 0 else "success"
            gh_client.create_check_run(
                repo_slug,
                head_sha,
                conclusion=conclusion,
                title=f"Smoke Code: {len(report.findings)} finding(s) ({crit_count} critical)",
                summary=report.to_markdown(),
            )
        return {"status": "reviewed", "pr": pr_number, "findings": len(report.findings)}

    if event_type == "pull_request_review_comment" and payload.get("action") == "created":
        comment = payload.get("comment") or {}
        pr = payload.get("pull_request") or {}
        pr_number = int(pr["number"])
        comment_id = int(comment["id"])
        body = comment.get("body") or ""
        parsed = parse_smoke_command(body)
        if not parsed:
            return {"status": "ignored", "reason": "no /smoke command"}
        cmd, arg = parsed
        reviewer = CodeReviewer(config=config)
        diff_hunk = comment.get("diff_hunk") or ""
        answer = reviewer.llm.generate(
            f"Reply concisely to this inline PR thread question/command (`/smoke {cmd} {arg}`):\n\n"
            f"File: {comment.get('path')}:{comment.get('line')}\nDiff hunk:\n{diff_hunk}"
        )
        gh_client.reply_to_review_comment(repo_slug, pr_number, comment_id, f"🥷💨 {answer}")
        return {"status": "replied_in_thread", "pr": pr_number, "comment_id": comment_id}

    if event_type == "issue_comment" and payload.get("action") == "created":
        issue = payload.get("issue") or {}
        if "pull_request" not in issue:
            return {"status": "ignored", "reason": "not a PR comment"}
        pr_number = int(issue["number"])
        body = (payload.get("comment") or {}).get("body") or ""
        parsed = parse_smoke_command(body)
        if not parsed:
            return {"status": "ignored", "reason": "no /smoke command"}
        cmd, arg = parsed
        if cmd == "learn" and arg:
            LearningsStore(config.target_repo_dir).add(arg, source=f"PR #{pr_number}")
            gh_client.post_issue_comment(repo_slug, pr_number, f"🥷💨 **Smoke Code learned:** `{arg}`")
            return {"status": "learned", "pr": pr_number}
        if cmd == "explain":
            diff_text = gh_client.get_pr_diff(repo_slug, pr_number)
            reviewer = CodeReviewer(config=config)
            ans = reviewer.llm.generate(f"Answer: {arg or 'Explain this PR.'}\n\n{diff_text[:12000]}")
            gh_client.post_issue_comment(repo_slug, pr_number, f"🥷💨 **Smoke Code Explanation**\n\n{ans}")
            return {"status": "explained", "pr": pr_number}
        if cmd == "test":
            from .agent import SmokeCodeAgent
            diff_text = gh_client.get_pr_diff(repo_slug, pr_number)
            agent = SmokeCodeAgent(config=config)
            res = AutoTestGenerator(config.target_repo_dir, agent.llm, agent.runner).generate_and_verify(diff_text)
            gh_client.post_issue_comment(
                repo_slug,
                pr_number,
                f"🥷💨 **Smoke Code Auto-Test Generator**\n- Files: `{', '.join(res.generated_files) or 'None'}`\n- Verified: `{res.verified}`",
            )
            return {"status": "tested", "pr": pr_number}

    return {"status": "ignored", "reason": f"unhandled event {event_type}"}


def run_webhook_server(
    host: str = "0.0.0.0",
    port: int = 8080,
    secret: Optional[str] = None,
    config: Optional[SmokeConfig] = None,
) -> None:
    """Start the Smoke Code GitHub Webhook HTTP server."""
    cfg = config or SmokeConfig()
    webhook_secret = secret or os.getenv("GITHUB_WEBHOOK_SECRET")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/health":
                self._send_json(200, {"status": "ok", "service": "smoke-code"})
            else:
                self._send_json(404, {"error": "not found"})

        def do_POST(self):
            if self.path != "/webhook":
                self._send_json(404, {"error": "not found"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            if webhook_secret:
                sig = self.headers.get("X-Hub-Signature-256")
                if not verify_github_signature(raw, sig, webhook_secret):
                    self._send_json(401, {"error": "invalid signature"})
                    return
            event_type = self.headers.get("X-GitHub-Event", "")
            try:
                payload = json.loads(raw.decode("utf-8"))
                result = handle_webhook_event(event_type, payload, cfg)
                self._send_json(200, result)
            except Exception as e:
                self._send_json(500, {"error": str(e)})

        def _send_json(self, code: int, data: Dict[str, Any]):
            body = json.dumps(data).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer((host, port), Handler)
    print(f"🥷💨 Smoke Code Webhook Server listening on http://{host}:{port}/webhook")
    server.serve_forever()
