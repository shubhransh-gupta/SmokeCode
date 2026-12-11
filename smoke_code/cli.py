"""
Command-line interface for Smoke Code.
Supports:
  smoke-code review   — AI PR/diff review with blast-radius & optional --fix
  smoke-code pr       — GitHub PR review & interactive /smoke command handler
  smoke-code heal     — Autonomous test-driven bug fixing
  smoke-code test-gen — Auto-generate & verify unit tests for changed code
  smoke-code init     — Create .smokecode.yaml in the repository
"""

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Optional

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table

from .agent import SmokeCodeAgent
from .config import SmokeConfig
from .forges import create_forge
from .git_ops import GitRepo
from .github_client import GitHubPRClient, parse_smoke_command
from .hooks import install_git_hooks, uninstall_git_hooks
from .issue_checker import extract_linked_issue_numbers
from .mcp_server import run_mcp_stdio
from .reviewer import CodeReviewer
from .runner import TestRunner
from .sarif import report_to_sarif_json
from .server import run_webhook_server
from .smokecode_config import DEFAULT_SMOKECODE_YAML, LearningsStore, SmokeCodeRepoConfig
from .test_gen import AutoTestGenerator

console = Console()

BANNER = """[bold cyan]
   ____              __          _____         __   
  / __/_ _  ___  ___/ /__ ____  / ___/__  ___/ /__ 
 _\\ \\/  ' \\/ _ \\/ _  / -_)___/ / /__/ _ \\/ _  / -_)
/___/_/_/_/\\___/\\_,_/\\__/      \\___/\\___/\\_,_/\\__/ 
[/bold cyan][dim]🥷💨 Smoke Code — AI PR Reviewer, Blast-Radius Analyzer & Self-Healing Agent[/dim]
"""

KNOWN_SUBCOMMANDS = {"review", "pr", "heal", "test-gen", "init", "serve", "mcp", "install-hooks", "uninstall-hooks"}


def _build_config(args) -> SmokeConfig:
    repo_path = Path(getattr(args, "repo", ".")).resolve()
    if not repo_path.is_dir():
        console.print(f"[red]Error: Directory '{repo_path}' does not exist.[/red]")
        sys.exit(1)
    cfg = SmokeConfig(
        provider=getattr(args, "provider", None),
        model=getattr(args, "model", None),
        api_key=getattr(args, "api_key", None),
        base_url=getattr(args, "base_url", None),
        max_healing_attempts=getattr(args, "max_attempts", 4),
        test_command=getattr(args, "test_cmd", None),
        target_repo_dir=repo_path,
        create_branch=not getattr(args, "no_branch", False),
        deep_review=getattr(args, "deep", False),
        use_sandbox=getattr(args, "sandbox", False),
        use_lsp=not getattr(args, "no_lsp", False),
    )
    try:
        cfg.validate()
    except ValueError as e:
        console.print(Panel(f"[bold red]Configuration Error:[/bold red]\n{e}", border_style="red"))
        sys.exit(1)
    return cfg


def _add_common_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--repo", "-r", type=str, default=".", help="Path to local git repo (default: .)")
    p.add_argument("--provider", "-p", type=str, default=None, help="LLM Provider: gemini, openai, anthropic, deepseek, nvidia, ollama, openrouter")
    p.add_argument("--model", "-m", type=str, default=None, help="Model identifier")
    p.add_argument("--api-key", "-k", type=str, default=None, help="API Key override")
    p.add_argument("--base-url", type=str, default=None, help="Custom API Base URL")


def cmd_init(args) -> None:
    repo_path = Path(args.repo).resolve()
    target = repo_path / ".smokecode.yaml"
    if target.exists() and not args.force:
        console.print(f"[yellow].smokecode.yaml already exists at {target}. Use --force to overwrite.[/yellow]")
        return
    target.write_text(DEFAULT_SMOKECODE_YAML, encoding="utf-8")
    console.print(f"[bold green]Created {target}[/bold green]")


def cmd_review(args) -> None:
    cfg = _build_config(args)
    git = GitRepo(cfg.target_repo_dir)
    if not git.is_git_repo():
        console.print("[red]Error: Target directory is not a git repository.[/red]")
        sys.exit(1)

    diff_text = git.get_diff(base=args.base, staged=args.staged)
    if not diff_text.strip():
        console.print("[yellow]No changes detected to review.[/yellow]")
        return

    reviewer = CodeReviewer(config=cfg)
    with console.status("[bold cyan]Smoke Code analyzing diff, blast radius, LSP & sandbox...[/bold cyan]", spinner="dots"):
        report = reviewer.review_diff(diff_text, deep=args.deep, sandbox=args.sandbox)

    if args.sarif:
        print(report_to_sarif_json(report))
    elif args.json:
        out = {
            "summary": report.summary,
            "stats": report.stats,
            "findings": [
                {
                    "file": f.file,
                    "line": f.line,
                    "severity": f.severity,
                    "category": f.category,
                    "title": f.title,
                    "body": f.body,
                    "suggestion": f.suggestion,
                    "confidence": f.confidence,
                    "source": f.source,
                    "proof_tier": f.proof_tier,
                }
                for f in report.findings
            ],
        }
        print(json.dumps(out, indent=2))
    elif args.markdown:
        print(report.to_markdown())
    else:
        console.print(Markdown(report.to_markdown()))

    if args.fix and report.findings:
        console.print("\n[bold cyan]Applying verified auto-fixes for review findings...[/bold cyan]")
        agent = SmokeCodeAgent(config=cfg)
        res = agent.fix_review_findings(report.findings, on_step=lambda m: console.print(f"  [dim]•[/dim] {m}"))
        status = "[bold green]VERIFIED & PASSING[/bold green]" if res["success"] else "[bold red]TESTS FAILED[/bold red]"
        console.print(f"Auto-fix outcome: {status} (patched: {', '.join(res['patched_files']) or 'none'})")

    if getattr(args, "fail_on_critical", False) and any(f.severity == "critical" for f in report.findings):
        sys.exit(1)


def cmd_heal(args) -> None:
    cfg = _build_config(args)
    issue = args.issue
    if not issue:
        issue = console.input("[bold yellow]Describe the bug to fix: [/bold yellow]").strip()
    if not issue:
        console.print("[red]Error: Bug description cannot be empty.[/red]")
        sys.exit(1)

    agent = SmokeCodeAgent(config=cfg)
    console.print(Panel(
        f"[bold white]Repo:[/bold white] {cfg.target_repo_dir}\n"
        f"[bold white]Issue:[/bold white] {issue}\n"
        f"[bold white]Provider:[/bold white] {agent.llm.provider.upper()} | [bold white]Model:[/bold white] {agent.llm.model}",
        title="[bold cyan]Smoke Code Heal Activated[/bold cyan]",
        border_style="cyan",
    ))

    with console.status("[bold cyan]Smoke Code diagnosing and healing code...[/bold cyan]", spinner="dots") as status:
        def on_step(msg: str):
            status.update(f"[bold cyan]{msg}[/bold cyan]")
            console.print(f"  [dim]•[/dim] {msg}")

        result = agent.solve_issue(issue_text=issue, on_step=on_step)

    table = Table(title="Smoke Code Execution Summary", border_style="cyan")
    table.add_column("Property", style="cyan")
    table.add_column("Value", style="white")
    status_str = "[bold green]RESOLVED & VERIFIED[/bold green]" if result["success"] else "[bold red]FAILED[/bold red]"
    table.add_row("Outcome", status_str)
    table.add_row("Healing Attempts", str(result["attempts"]))
    table.add_row("Patched Files", ", ".join(result["patched_files"]) or "None")
    if result.get("branch"):
        table.add_row("Git Branch", result["branch"])
    if result.get("commit_message"):
        table.add_row("Git Commit", result["commit_message"])
    table.add_row("Test Suite", result.get("test_command", "Unknown"))
    console.print("\n")
    console.print(table)


def cmd_test_gen(args) -> None:
    cfg = _build_config(args)
    git = GitRepo(cfg.target_repo_dir)
    diff_text = git.get_diff(base=args.base, staged=args.staged)
    if not diff_text.strip():
        console.print("[yellow]No changes detected for test generation.[/yellow]")
        return

    agent = SmokeCodeAgent(config=cfg)
    gen = AutoTestGenerator(cfg.target_repo_dir, agent.llm, agent.runner)
    with console.status("[bold cyan]Generating & verifying unit tests...[/bold cyan]", spinner="dots"):
        res = gen.generate_and_verify(diff_text, on_step=lambda m: console.print(f"  [dim]•[/dim] {m}"))

    status = "[bold green]ALL TESTS PASS[/bold green]" if res.verified else "[bold red]TEST FAILURES[/bold red]"
    console.print(f"Generated: {', '.join(res.generated_files) or 'None'} | Verification: {status}")


def cmd_pr(args) -> None:
    cfg = _build_config(args)
    forge = create_forge(getattr(args, "forge", None), token=args.github_token)
    if forge.name != "github":
        repo_slug = (
            args.gh_repo
            or os.getenv("CI_PROJECT_PATH")
            or os.getenv("CI_PROJECT_ID")
            or os.getenv("BITBUCKET_REPO_FULL_NAME")
        )
        pr_number_val = (
            args.pr_number
            or (int(os.getenv("CI_MERGE_REQUEST_IID")) if os.getenv("CI_MERGE_REQUEST_IID") else None)
            or (int(os.getenv("BITBUCKET_PR_ID")) if os.getenv("BITBUCKET_PR_ID") else None)
        )
        if not repo_slug or not pr_number_val:
            console.print(f"[red]Error: --gh-repo and --pr-number are required for {forge.name}.[/red]")
            sys.exit(1)
        pr_meta = forge.get_pr(repo_slug, pr_number_val)
        diff_text = forge.get_diff(repo_slug, pr_number_val)
        existing = forge.list_inline_comments(repo_slug, pr_number_val)
        reviewer = CodeReviewer(config=cfg)
        report = reviewer.review_diff(diff_text, pr_title=pr_meta.title, pr_body=pr_meta.body, existing_comments=existing, deep=args.deep)
        forge.upsert_summary(repo_slug, pr_number_val, report.to_markdown())
        if pr_meta.head_sha and report.findings:
            forge.post_inline_comments(repo_slug, pr_number_val, pr_meta.head_sha, report.findings)
            crit_count = sum(1 for f in report.findings if f.severity == "critical")
            forge.set_commit_status(
                repo_slug,
                pr_meta.head_sha,
                conclusion="action_required" if crit_count > 0 else "success",
                title=f"Smoke Code: {len(report.findings)} finding(s)",
                summary=report.to_markdown(),
            )
        console.print(f"[bold green]Posted {forge.name} review to {repo_slug}#{pr_number_val}.[/bold green]")
        return

    repo_slug = args.gh_repo or os.getenv("GITHUB_REPOSITORY")
    gh = GitHubPRClient(token=args.github_token, repo=repo_slug)
    pr_number: Optional[int] = args.pr_number
    comment_body: str = ""

    event_path = os.getenv("GITHUB_EVENT_PATH")
    if event_path and Path(event_path).is_file():
        event = json.loads(Path(event_path).read_text(encoding="utf-8"))
        if not pr_number:
            if "pull_request" in event:
                pr_number = int(event["pull_request"]["number"])
            elif "issue" in event and "pull_request" in event["issue"]:
                pr_number = int(event["issue"]["number"])
        if "comment" in event:
            comment_body = event["comment"].get("body") or ""

    if not repo_slug or not pr_number:
        console.print("[red]Error: --gh-repo and --pr-number (or GitHub Actions PR event) are required.[/red]")
        sys.exit(1)

    pr_data = gh.get_pr(repo_slug, pr_number)
    pr_title = pr_data.get("title", "")
    pr_body = pr_data.get("body") or ""
    head_sha = pr_data.get("head", {}).get("sha", "")

    repo_cfg = SmokeCodeRepoConfig.load(cfg.target_repo_dir)

    # Check if triggered by an interactive /smoke command (issue_comment or inline pull_request_review_comment)
    parsed_cmd = parse_smoke_command(comment_body)
    if parsed_cmd:
        cmd_name, cmd_arg = parsed_cmd
        # If this is an inline review thread comment, reply directly in the thread
        if event_path and Path(event_path).is_file():
            ev_data = json.loads(Path(event_path).read_text(encoding="utf-8"))
            if "comment" in ev_data and ev_data["comment"].get("diff_hunk") and ev_data["comment"].get("id"):
                cid = int(ev_data["comment"]["id"])
                reviewer = CodeReviewer(config=cfg, repo_config=repo_cfg)
                ans = reviewer.llm.generate(
                    f"Reply concisely to `/smoke {cmd_name} {cmd_arg}` on {ev_data['comment'].get('path')}:{ev_data['comment'].get('line')}:\n"
                    f"{ev_data['comment'].get('diff_hunk')}"
                )
                gh.reply_to_review_comment(repo_slug, pr_number, cid, f"🥷💨 {ans}")
                return
        if cmd_name == "learn" and cmd_arg:
            LearningsStore(cfg.target_repo_dir).add(cmd_arg, source=f"PR #{pr_number}")
            gh.post_issue_comment(repo_slug, pr_number, f"🥷💨 **Smoke Code learned:** `{cmd_arg}`")
            return
        if cmd_name == "explain":
            diff_text = gh.get_pr_diff(repo_slug, pr_number)
            reviewer = CodeReviewer(config=cfg, repo_config=repo_cfg)
            answer = reviewer.llm.generate(
                f"Explain this PR or answer the user's question: {cmd_arg or 'Explain what this PR does.'}\n\nDiff:\n{diff_text[:12000]}"
            )
            gh.post_issue_comment(repo_slug, pr_number, f"🥷💨 **Smoke Code Explanation**\n\n{answer}")
            return
        if cmd_name == "test":
            diff_text = gh.get_pr_diff(repo_slug, pr_number)
            agent = SmokeCodeAgent(config=cfg)
            gen = AutoTestGenerator(cfg.target_repo_dir, agent.llm, agent.runner)
            res = gen.generate_and_verify(diff_text)
            gh.post_issue_comment(
                repo_slug,
                pr_number,
                f"🥷💨 **Smoke Code Auto-Test Generator**\n"
                f"- Files: `{', '.join(res.generated_files) or 'None'}`\n"
                f"- Verified (`{res.test_command}`): `{'PASS ✅' if res.verified else 'FAIL ❌'}`",
            )
            return

    # Standard PR review (or /smoke review)
    if not parsed_cmd:
        if not repo_cfg.reviews.auto_review.enabled:
            console.print("[yellow]Auto-review is disabled in .smokecode.yaml.[/yellow]")
            return
        if any(kw.lower() in pr_title.lower() for kw in repo_cfg.reviews.auto_review.ignore_title_keywords):
            console.print(f"[yellow]Skipping PR '{pr_title}' due to ignore_title_keywords.[/yellow]")
            return

    diff_text = gh.get_pr_diff(repo_slug, pr_number)
    existing = gh.list_review_comments(repo_slug, pr_number)
    linked_nums = extract_linked_issue_numbers(f"{pr_title}\n{pr_body}")
    linked_issues = []
    for num in linked_nums[:3]:
        try:
            linked_issues.append(gh.get_issue(repo_slug, num))
        except Exception:
            pass

    reviewer = CodeReviewer(config=cfg, repo_config=repo_cfg)
    report = reviewer.review_diff(
        diff_text=diff_text,
        pr_title=pr_title,
        pr_body=pr_body,
        existing_comments=existing,
        deep=args.deep,
        linked_issues=linked_issues,
    )

    gh.upsert_summary_comment(repo_slug, pr_number, report.to_markdown())
    if head_sha and report.findings:
        gh.post_inline_review(repo_slug, pr_number, head_sha, report.findings)
    if head_sha:
        crit_count = sum(1 for f in report.findings if f.severity == "critical")
        gh.create_check_run(
            repo_slug,
            head_sha,
            conclusion="action_required" if crit_count > 0 else "success",
            title=f"Smoke Code: {len(report.findings)} finding(s) ({crit_count} critical)",
            summary=report.to_markdown(),
        )

    console.print(f"[bold green]Posted Smoke Code review to {repo_slug}#{pr_number} ({len(report.findings)} inline findings).[/bold green]")


def main() -> None:
    # Backward compatibility: if first positional arg is not a subcommand or flag, route to `heal`
    argv = sys.argv[1:]
    if argv and not argv[0].startswith("-") and argv[0] not in KNOWN_SUBCOMMANDS:
        argv = ["heal"] + argv

    parser = argparse.ArgumentParser(
        prog="smoke-code",
        description="Smoke Code — AI PR Reviewer, Blast-Radius Analyzer & Autonomous Self-Healing Agent",
    )
    sub = parser.add_subparsers(dest="command")

    # review
    p_rev = sub.add_parser("review", help="Review local git diff (staged, uncommitted, or vs base branch)")
    _add_common_flags(p_rev)
    p_rev.add_argument("--base", "-b", type=str, default=None, help="Base branch/ref to diff against (e.g. main)")
    p_rev.add_argument("--staged", action="store_true", help="Review staged changes only")
    p_rev.add_argument("--deep", action="store_true", help="Run multi-perspective deep security & performance review")
    p_rev.add_argument("--sandbox", action="store_true", help="Run adversarial bug reproducers in isolated sandbox")
    p_rev.add_argument("--no-lsp", action="store_true", help="Disable live LSP compiler diagnostics")
    p_rev.add_argument("--fix", action="store_true", help="Auto-fix findings and verify with test suite")
    p_rev.add_argument("--fail-on-critical", action="store_true", help="Exit with code 1 if critical findings exist")
    p_rev.add_argument("--test-cmd", "-t", type=str, default=None, help="Custom test command for --fix")
    p_rev.add_argument("--max-attempts", type=int, default=4, help="Max auto-fix iterations")
    p_rev.add_argument("--markdown", action="store_true", help="Output raw Markdown report")
    p_rev.add_argument("--json", action="store_true", help="Output JSON report")
    p_rev.add_argument("--sarif", action="store_true", help="Output SARIF 2.1.0 report")

    # pr
    p_pr = sub.add_parser("pr", help="Review a GitHub/GitLab/Bitbucket PR/MR & handle /smoke commands")
    _add_common_flags(p_pr)
    p_pr.add_argument("--forge", type=str, default=None, help="Forge provider: github, gitlab, bitbucket (auto-detected)")
    p_pr.add_argument("--gh-repo", type=str, default=None, help="Repo slug (owner/name or GitLab project path)")
    p_pr.add_argument("--pr-number", type=int, default=None, help="PR / MR number")
    p_pr.add_argument("--github-token", type=str, default=None, help="Forge API token override")
    p_pr.add_argument("--deep", action="store_true", help="Run multi-perspective deep review")

    # heal
    p_heal = sub.add_parser("heal", help="Autonomously diagnose and fix failing tests")
    p_heal.add_argument("issue", nargs="?", help="Description of the bug or issue to resolve")
    _add_common_flags(p_heal)
    p_heal.add_argument("--test-cmd", "-t", type=str, default=None, help="Custom test command")
    p_heal.add_argument("--max-attempts", type=int, default=4, help="Max healing iterations (default: 4)")
    p_heal.add_argument("--no-branch", action="store_true", help="Do not create a git branch")

    # test-gen
    p_tg = sub.add_parser("test-gen", help="Generate and verify unit tests for changed code")
    _add_common_flags(p_tg)
    p_tg.add_argument("--base", "-b", type=str, default=None, help="Base branch/ref")
    p_tg.add_argument("--staged", action="store_true", help="Use staged changes")
    p_tg.add_argument("--test-cmd", "-t", type=str, default=None, help="Custom test command")

    # init
    p_init = sub.add_parser("init", help="Create .smokecode.yaml in the repository")
    p_init.add_argument("--repo", "-r", type=str, default=".", help="Path to repo")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing .smokecode.yaml")

    # serve
    p_serve = sub.add_parser("serve", help="Run GitHub App / Webhook HTTP server")
    _add_common_flags(p_serve)
    p_serve.add_argument("--host", type=str, default="0.0.0.0", help="Bind host (default: 0.0.0.0)")
    p_serve.add_argument("--port", type=int, default=8080, help="Bind port (default: 8080)")
    p_serve.add_argument("--secret", type=str, default=None, help="GitHub webhook secret")

    # mcp
    p_mcp = sub.add_parser("mcp", help="Run Smoke Code as a stdio MCP server for IDEs")
    p_mcp.add_argument("--repo", "-r", type=str, default=".", help="Default repository path")

    # install-hooks / uninstall-hooks
    p_ih = sub.add_parser("install-hooks", help="Install Smoke Code git pre-commit / pre-push hooks")
    p_ih.add_argument("--repo", "-r", type=str, default=".", help="Path to git repo")
    p_ih.add_argument("--hooks", nargs="+", default=["pre-commit"], choices=["pre-commit", "pre-push"], help="Hooks to install")

    p_uh = sub.add_parser("uninstall-hooks", help="Remove Smoke Code managed git hooks")
    p_uh.add_argument("--repo", "-r", type=str, default=".", help="Path to git repo")

    args = parser.parse_args(argv)
    if args.command != "mcp" and not getattr(args, "json", False) and not getattr(args, "markdown", False) and not getattr(args, "sarif", False):
        console.print(BANNER)

    if args.command == "review":
        cmd_review(args)
    elif args.command == "pr":
        cmd_pr(args)
    elif args.command == "heal":
        cmd_heal(args)
    elif args.command == "test-gen":
        cmd_test_gen(args)
    elif args.command == "init":
        cmd_init(args)
    elif args.command == "serve":
        cfg = _build_config(args)
        run_webhook_server(host=args.host, port=args.port, secret=args.secret, config=cfg)
    elif args.command == "mcp":
        run_mcp_stdio(Path(args.repo).resolve())
    elif args.command == "install-hooks":
        installed = install_git_hooks(Path(args.repo).resolve(), hooks=args.hooks)
        console.print(f"[bold green]Installed git hooks:[/bold green] {', '.join(str(p) for p in installed)}")
    elif args.command == "uninstall-hooks":
        removed = uninstall_git_hooks(Path(args.repo).resolve())
        console.print(f"[bold green]Removed git hooks:[/bold green] {', '.join(removed) or 'none'}")
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
