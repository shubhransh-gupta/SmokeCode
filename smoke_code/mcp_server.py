"""
Model Context Protocol (MCP) stdio server for Smoke Code.
Allows Antigravity, Cursor, and Claude Code to invoke Smoke Code tools directly inside the IDE.
"""

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from .agent import SmokeCodeAgent
from .config import SmokeConfig
from .diff_parser import parse_unified_diff
from .git_ops import GitRepo
from .impact import ImpactAnalyzer
from .reviewer import CodeReviewer
from .test_gen import AutoTestGenerator


MCP_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "smoke_review",
        "description": "Review git diff with Smoke Code (walkthrough, blast radius, static/linter scan, and AI findings).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_dir": {"type": "string", "description": "Repository path (default: cwd)"},
                "base": {"type": "string", "description": "Base git ref (e.g. main)"},
                "staged": {"type": "boolean", "description": "Review staged changes only"},
                "deep": {"type": "boolean", "description": "Run deep security & performance passes"},
            },
        },
    },
    {
        "name": "smoke_impact",
        "description": "Analyze cross-file blast radius and impacted test files for current git changes.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_dir": {"type": "string"},
                "base": {"type": "string"},
            },
        },
    },
    {
        "name": "smoke_fix",
        "description": "Autonomously fix a bug or failing tests and verify with the project's test runner.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "issue": {"type": "string", "description": "Bug or test failure description"},
                "repo_dir": {"type": "string"},
                "test_command": {"type": "string"},
            },
            "required": ["issue"],
        },
    },
    {
        "name": "smoke_test_gen",
        "description": "Generate runnable unit tests for changed code and verify them with TestRunner.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_dir": {"type": "string"},
                "base": {"type": "string"},
            },
        },
    },
]


def handle_mcp_request(req: Dict[str, Any], default_repo_dir: Path) -> Optional[Dict[str, Any]]:
    """Process a single JSON-RPC 2.0 MCP request."""
    req_id = req.get("id")
    method = req.get("method", "")
    params = req.get("params") or {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "smoke-code", "version": "2.1.0"},
            },
        }
    if method == "notifications/initialized":
        return None
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS}}

    if method == "tools/call":
        name = params.get("name", "")
        args = params.get("arguments") or {}
        repo_dir = Path(args.get("repo_dir") or default_repo_dir).resolve()
        try:
            text = _execute_tool(name, args, repo_dir)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": text}]},
            }
        except Exception as e:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"isError": True, "content": [{"type": "text", "text": str(e)}]},
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def _execute_tool(name: str, args: Dict[str, Any], repo_dir: Path) -> str:
    git = GitRepo(repo_dir)
    if name == "smoke_impact":
        diff_text = git.get_diff(base=args.get("base"))
        files = parse_unified_diff(diff_text)
        return ImpactAnalyzer(repo_dir).analyze(files).to_markdown()

    cfg = SmokeConfig(
        target_repo_dir=repo_dir,
        deep_review=bool(args.get("deep", False)),
        test_command=args.get("test_command"),
    )
    cfg.validate()

    if name == "smoke_review":
        diff_text = git.get_diff(base=args.get("base"), staged=bool(args.get("staged", False)))
        if not diff_text.strip():
            return "No changes detected to review."
        report = CodeReviewer(config=cfg).review_diff(diff_text, deep=bool(args.get("deep", False)))
        return report.to_markdown()

    if name == "smoke_fix":
        agent = SmokeCodeAgent(config=cfg)
        res = agent.solve_issue(str(args.get("issue") or "Fix failing tests"))
        return json.dumps(res, indent=2)

    if name == "smoke_test_gen":
        diff_text = git.get_diff(base=args.get("base"))
        agent = SmokeCodeAgent(config=cfg)
        res = AutoTestGenerator(repo_dir, agent.llm, agent.runner).generate_and_verify(diff_text)
        return json.dumps(
            {
                "generated_files": res.generated_files,
                "verified": res.verified,
                "test_command": res.test_command,
                "test_output": res.test_output,
            },
            indent=2,
        )

    raise ValueError(f"Unknown tool: {name}")


def run_mcp_stdio(repo_dir: Path) -> None:
    """Run MCP server over stdin/stdout JSON-RPC lines."""
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = handle_mcp_request(req, repo_dir)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
