import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from smoke_code.agent import SmokeCodeAgent
from smoke_code.config import PatchConfig, SmokeConfig
from smoke_code.diff_parser import parse_unified_diff
from smoke_code.github_client import GitHubPRClient, parse_smoke_command
from smoke_code.impact import ImpactAnalyzer
from smoke_code.reviewer import CodeReviewer, ReviewFinding, SUMMARY_MARKER
from smoke_code.runner import TestRunner
from smoke_code.smokecode_config import LearningsStore, SmokeCodeRepoConfig
from smoke_code.static_analyzer import StaticAnalyzer
from smoke_code.test_gen import AutoTestGenerator


SAMPLE_DIFF = """diff --git a/app/auth.py b/app/auth.py
index 1111111..2222222 100644
--- a/app/auth.py
+++ b/app/auth.py
@@ -1,5 +1,9 @@
-def login(user):
-    return user == "admin"
+def login(user, roles=[]):
+    try:
+        return eval(user)
+    except:
+        return False
"""


def test_config_defaults_and_alias():
    cfg = SmokeConfig()
    assert cfg.max_healing_attempts == 4
    assert PatchConfig is SmokeConfig


def test_runner_detection(tmp_path):
    runner = TestRunner(repo_dir=tmp_path)
    assert runner.detect_test_command() == "pytest"


def test_diff_parser_lines_and_formatting():
    files = parse_unified_diff(SAMPLE_DIFF)
    assert len(files) == 1
    df = files[0]
    assert df.path == "app/auth.py"
    assert df.status == "modified"
    assert df.additions == 5
    assert df.deletions == 2
    assert df.commentable_lines == {1, 2, 3, 4, 5}
    assert df.nearest_commentable_line(99) == 5
    formatted = df.format_numbered_diff()
    assert "[L1] +def login(user, roles=[]):" in formatted


def test_smokecode_config_and_learnings(tmp_path):
    cfg_file = tmp_path / ".smokecode.yaml"
    cfg_file.write_text(
        """
language: "en-US"
reviews:
  profile: "chill"
  path_filters:
    - "!dist/**"
    - "!*.lock"
  path_instructions:
    - path: "app/**"
      instructions: "Check auth invariants."
""",
        encoding="utf-8",
    )
    rc = SmokeCodeRepoConfig.load(tmp_path)
    assert rc.reviews.profile == "chill"
    assert rc.should_review_file("app/auth.py") is True
    assert rc.should_review_file("dist/bundle.js") is False
    assert rc.instructions_for_file("app/auth.py") == ["Check auth invariants."]

    store = LearningsStore(tmp_path)
    store.add("Always validate JWT expiry", scope="app/**")
    assert store.for_files(["app/auth.py"]) == ["Always validate JWT expiry"]


def test_static_analyzer_catches_ast_and_secrets():
    code = (
        'API_KEY = "sk-1234567890abcdef1234567890"\n'
        "def bad(items=[]):\n"
        "    try:\n"
        "        return eval('1+1')\n"
        "    except:\n"
        "        return None\n"
    )
    analyzer = StaticAnalyzer()
    findings = analyzer.analyze_file("app/auth.py", code, changed_lines={1, 2, 3, 4, 5, 6})
    titles = [f.title for f in findings]
    assert any("secret" in t.lower() or "key" in t.lower() for t in titles)
    assert any("Mutable default" in t for t in titles)
    assert any("eval()" in t for t in titles)
    assert any("Bare `except:`" in t for t in titles)


def test_impact_analyzer_detects_downstream_callers_and_tests(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "tests").mkdir()
    auth_file = tmp_path / "app" / "auth.py"
    auth_file.write_text("def verify_token(tok):\n    return tok == 'ok'\n", encoding="utf-8")
    (tmp_path / "app" / "routes.py").write_text("from app.auth import verify_token\n", encoding="utf-8")
    (tmp_path / "tests" / "test_auth.py").write_text("from app.auth import verify_token\n", encoding="utf-8")

    diff = """diff --git a/app/auth.py b/app/auth.py
--- a/app/auth.py
+++ b/app/auth.py
@@ -1,2 +1,2 @@
-def verify_token(tok):
+def verify_token(tok, strict=True):
     return tok == 'ok'
"""
    files = parse_unified_diff(diff)
    impact = ImpactAnalyzer(tmp_path).analyze(files)
    assert "verify_token" in impact.changed_symbols
    assert "app/routes.py" in impact.impacted_files
    assert "tests/test_auth.py" in impact.impacted_tests


def test_code_reviewer_with_guardrail_and_deep_mode(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "auth.py").write_text(
        "def login(user, roles=[]):\n    try:\n        return eval(user)\n    except:\n        return False\n",
        encoding="utf-8",
    )

    mock_llm = MagicMock()
    mock_llm.generate.side_effect = [
        json.dumps({
            "summary": "Refactored login function.",
            "walkthrough": [{"file": "app/auth.py", "summary": "Updated login", "risk": "high"}],
            "sequence_diagram": "sequenceDiagram\n  User->>Auth: login()",
            "poem": "Code flows like smoke in the night.",
            "findings": [
                {
                    "file": "app/auth.py",
                    "line": 3,
                    "severity": "critical",
                    "category": "security",
                    "title": "Arbitrary code execution",
                    "body": "Remove eval.",
                    "suggestion": "        return user == 'admin'",
                    "confidence": 0.95,
                },
                {
                    "file": "nonexistent/hallucinated.py",
                    "line": 10,
                    "severity": "warning",
                    "category": "bug",
                    "title": "Hallucinated file",
                    "body": "Should be dropped by guardrail.",
                    "confidence": 0.9,
                },
            ],
        }),
        json.dumps({"findings": []}),  # deep security pass
        json.dumps({"findings": []}),  # deep perf pass
    ]

    cfg = SmokeConfig(api_key="test-key", target_repo_dir=tmp_path, deep_review=True)
    reviewer = CodeReviewer(config=cfg, llm=mock_llm)
    report = reviewer.review_diff(SAMPLE_DIFF, pr_title="Update login")

    assert all(f.file == "app/auth.py" for f in report.findings)
    assert not any(f.file == "nonexistent/hallucinated.py" for f in report.findings)

    md = report.to_markdown()
    assert SUMMARY_MARKER in md
    assert "```mermaid" in md
    assert "Blast Radius" in md
    assert "Smoke Code Poem" in md

    crit = [f for f in report.findings if f.title == "Arbitrary code execution"][0]
    assert "```suggestion" in crit.to_github_comment_body()


def test_auto_test_generator_and_verified_fix(tmp_path):
    (tmp_path / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_calc.py").write_text(
        "from calc import add\ndef test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )

    cfg = SmokeConfig(api_key="test-key", target_repo_dir=tmp_path)
    mock_llm = MagicMock()
    mock_llm.generate.return_value = json.dumps({
        "calc.py": "def add(a, b):\n    return a + b\n"
    })

    agent = SmokeCodeAgent(config=cfg)
    agent.llm = mock_llm
    findings = [
        ReviewFinding(
            file="calc.py",
            line=2,
            severity="critical",
            category="bug",
            title="Wrong operator",
            body="Uses subtraction instead of addition.",
            suggestion="    return a + b",
        )
    ]
    res = agent.fix_review_findings(findings)
    assert res["success"] is True
    assert "calc.py" in res["patched_files"]

    # Test AutoTestGenerator
    diff = """diff --git a/calc.py b/calc.py
--- a/calc.py
+++ b/calc.py
@@ -1,2 +1,2 @@
 def add(a, b):
-    return a - b
+    return a + b
"""
    gen_llm = MagicMock()
    gen_llm.generate.return_value = json.dumps({
        "tests/test_calc_gen.py": "from calc import add\ndef test_add_zero():\n    assert add(0, 5) == 5\n"
    })
    gen = AutoTestGenerator(tmp_path, gen_llm, agent.runner)
    tg_res = gen.generate_and_verify(diff)
    assert tg_res.verified is True
    assert "tests/test_calc_gen.py" in tg_res.generated_files


def test_parse_smoke_command_and_github_upsert():
    assert parse_smoke_command("/smoke review") == ("review", "")
    assert parse_smoke_command("@smoke-code learn Use dataclasses") == ("learn", "Use dataclasses")
    assert parse_smoke_command("LGTM!") is None

    gh = GitHubPRClient(token="ghp_testtoken1234567890")
    with patch("smoke_code.github_client.requests.get") as mock_get, \
         patch("smoke_code.github_client.requests.patch") as mock_patch:
        mock_get.return_value.json.return_value = [{"id": 99, "body": f"{SUMMARY_MARKER}\nold"}]
        mock_get.return_value.raise_for_status = lambda: None
        mock_patch.return_value.json.return_value = {"id": 99}
        mock_patch.return_value.raise_for_status = lambda: None

        res = gh.upsert_summary_comment("owner/repo", 1, f"{SUMMARY_MARKER}\nnew")
        assert res["id"] == 99
        mock_patch.assert_called_once()


def test_symbol_index_and_rag_context(tmp_path):
    (tmp_path / "lib.py").write_text(
        'def hash_password(pw, salt):\n    """Hash a password with salt."""\n    return pw + salt\n',
        encoding="utf-8",
    )
    (tmp_path / "handler.py").write_text("from lib import hash_password\n", encoding="utf-8")
    diff = """diff --git a/handler.py b/handler.py
--- a/handler.py
+++ b/handler.py
@@ -1,1 +1,2 @@
 from lib import hash_password
+res = hash_password("abc", "xyz")
"""
    files = parse_unified_diff(diff)
    from smoke_code.indexer import SymbolIndex
    ctx = SymbolIndex(tmp_path).resolve_diff_context(files)
    assert "hash_password" in ctx
    assert "lib.py:1" in ctx


def test_linter_hub_parses_ruff_json(tmp_path):
    from smoke_code.linters import LinterHub
    hub = LinterHub(tmp_path)
    (tmp_path / "a.py").write_text("import os\n", encoding="utf-8")
    diff = """diff --git a/a.py b/a.py
--- a/a.py
+++ b/a.py
@@ -1,0 +1,1 @@
+import os
"""
    files = parse_unified_diff(diff)
    with patch("smoke_code.linters.shutil.which", side_effect=lambda t: "/usr/bin/ruff" if t == "ruff" else None), \
         patch.object(hub, "_run_cmd", return_value=json.dumps([
             {"filename": "a.py", "location": {"row": 1}, "code": "F401", "message": "`os` imported but unused"}
         ])):
        findings = hub.run_on_diff(files)
    assert len(findings) == 1
    assert findings[0].title == "Ruff F401"
    assert findings[0].source == "linter:ruff"


def test_issue_spec_checker_and_coverage_gate(tmp_path):
    from smoke_code.coverage_gate import CoverageGate
    from smoke_code.issue_checker import IssueSpecChecker, extract_linked_issue_numbers

    assert extract_linked_issue_numbers("Fixes #42 and closes #99") == [42, 99]

    mock_llm = MagicMock()
    mock_llm.generate.return_value = json.dumps({
        "results": [{"issue_number": 42, "title": "Auth bug", "satisfied": True, "summary": "Fixed.", "gaps": []}]
    })
    res = IssueSpecChecker(mock_llm).check([{"number": 42, "title": "Auth bug", "body": "Fix login"}], "Updated auth.py")
    assert len(res) == 1 and res[0].satisfied is True

    (tmp_path / "coverage.xml").write_text(
        '<coverage><packages><package><classes>'
        '<class filename="app/auth.py" line-rate="0.85"/>'
        '<class filename="app/low.py" line-rate="0.40"/>'
        '</classes></package></packages></coverage>',
        encoding="utf-8",
    )
    cov = CoverageGate(tmp_path, threshold=70.0).evaluate(["app/auth.py", "app/low.py"])
    assert cov.available is True
    assert cov.passed is False
    assert cov.below_threshold == ["app/low.py"]


def test_map_reduce_large_pr_chunking(tmp_path):
    diffs = []
    for i in range(10):
        fp = tmp_path / f"mod_{i}.py"
        fp.write_text(f"def fn_{i}():\n    return {i}\n", encoding="utf-8")
        diffs.append(
            f"diff --git a/mod_{i}.py b/mod_{i}.py\n"
            f"--- a/mod_{i}.py\n+++ b/mod_{i}.py\n"
            f"@@ -1,2 +1,2 @@\n def fn_{i}():\n-    return 0\n+    return {i}\n"
        )
    large_diff = "\n".join(diffs)

    mock_llm = MagicMock()
    mock_llm.generate.return_value = json.dumps({
        "summary": "Chunk reviewed.",
        "walkthrough": [],
        "sequence_diagram": "",
        "poem": "",
        "findings": [],
    })
    cfg = SmokeConfig(api_key="test-key", target_repo_dir=tmp_path)
    report = CodeReviewer(config=cfg, llm=mock_llm).review_diff(large_diff)
    assert report.stats["files_reviewed"] == 10
    assert mock_llm.generate.call_count == 2  # 10 files / CHUNK_SIZE=6 -> 2 parallel chunks


def test_webhook_server_and_mcp_server(tmp_path):
    import hashlib
    import hmac
    from smoke_code.mcp_server import handle_mcp_request
    from smoke_code.server import handle_webhook_event, verify_github_signature

    secret = "supersecret"
    body = b'{"hello":"world"}'
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    assert verify_github_signature(body, sig, secret) is True
    assert verify_github_signature(body, "sha256=bad", secret) is False

    cfg = SmokeConfig(api_key="test-key", target_repo_dir=tmp_path)
    mock_gh = MagicMock()
    res = handle_webhook_event(
        "issue_comment",
        {
            "action": "created",
            "repository": {"full_name": "shubhransh-gupta/SmokeCode"},
            "issue": {"number": 7, "pull_request": {}},
            "comment": {"body": "/smoke learn Always use type hints"},
        },
        config=cfg,
        gh=mock_gh,
    )
    assert res["status"] == "learned"
    mock_gh.post_issue_comment.assert_called_once()

    init_resp = handle_mcp_request({"jsonrpc": "2.0", "id": 1, "method": "initialize"}, tmp_path)
    assert init_resp["result"]["serverInfo"]["name"] == "smoke-code"
    list_resp = handle_mcp_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, tmp_path)
    tool_names = [t["name"] for t in list_resp["result"]["tools"]]
    assert set(tool_names) == {"smoke_review", "smoke_impact", "smoke_fix", "smoke_test_gen"}


def test_forge_abstraction_gitlab_bitbucket_and_autodetect(monkeypatch):
    from smoke_code.forges import BitbucketForge, GitLabForge, create_forge

    monkeypatch.setenv("GITLAB_TOKEN", "glpat-test")
    monkeypatch.setenv("GITLAB_CI", "true")
    forge = create_forge()
    assert isinstance(forge, GitLabForge)

    monkeypatch.delenv("GITLAB_CI", raising=False)
    monkeypatch.setenv("BITBUCKET_TOKEN", "bb-test")
    monkeypatch.setenv("BITBUCKET_BUILD_NUMBER", "12")
    forge_bb = create_forge()
    assert isinstance(forge_bb, BitbucketForge)

    with patch("smoke_code.forges.gitlab.requests.get") as mock_get:
        mock_get.return_value.json.return_value = {
            "changes": [{"old_path": "a.py", "new_path": "a.py", "diff": "@@ -1 +1 @@\n-x=1\n+x=2\n"}]
        }
        mock_get.return_value.raise_for_status = lambda: None
        diff = forge.get_diff("group/proj", 10)
        assert "diff --git a/a.py b/a.py" in diff


def test_sarif_2_1_0_exporter():
    from smoke_code.reviewer import ReviewReport
    from smoke_code.sarif import report_to_sarif

    report = ReviewReport(
        summary="Test",
        findings=[
            ReviewFinding(
                file="app/auth.py",
                line=12,
                severity="critical",
                category="security",
                title="SQL Injection",
                body="Use parameterized queries.",
                proof_tier="PROVEN IN SANDBOX",
            )
        ],
    )
    sarif = report_to_sarif(report)
    assert sarif["version"] == "2.1.0"
    assert len(sarif["runs"]) == 1
    res = sarif["runs"][0]["results"][0]
    assert res["level"] == "error"
    assert res["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "app/auth.py"
    assert res["locations"][0]["physicalLocation"]["region"]["startLine"] == 12
    assert res["properties"]["proof_tier"] == "PROVEN IN SANDBOX"


def test_sandbox_runner_and_adversarial_proof(tmp_path):
    from smoke_code.sandbox import SandboxRunner

    (tmp_path / "buggy.py").write_text("def div(a, b):\n    return a / b\n", encoding="utf-8")
    runner = SandboxRunner(tmp_path, mode="isolated-fs")
    res = runner.run_command("python3 -c \"from buggy import div; assert div(4, 2) == 2\"")
    assert res.passed is True
    assert res.mode == "isolated-fs"

    # Prove a real ZeroDivisionError finding in sandbox
    mock_llm = MagicMock()
    mock_llm.generate.return_value = json.dumps({
        "filename": "_smoke_repro.py",
        "command": "python3 _smoke_repro.py",
        "code": "from buggy import div\ndiv(1, 0)\n",
    })
    finding = ReviewFinding(
        file="buggy.py",
        line=2,
        severity="critical",
        category="bug",
        title="ZeroDivisionError on b=0",
        body="Division by zero is unhandled.",
    )
    proven, evidence = runner.prove_finding(finding, mock_llm)
    assert proven is True
    assert "ZeroDivisionError" in evidence
    assert not (tmp_path / "_smoke_repro.py").exists()  # Host repo remains clean!


def test_polyglot_ast_and_lsp_framing(tmp_path):
    from io import BytesIO
    from smoke_code.lsp_client import LSPClient, encode_lsp_message, read_lsp_message
    from smoke_code.polyglot import extract_polyglot_symbols

    go_syms = extract_polyglot_symbols("srv.go", "type Server struct{}\nfunc (s *Server) Start(port int) error { return nil }\n")
    assert {s.name for s in go_syms} >= {"Server", "Start"}

    ts_syms = extract_polyglot_symbols("api.ts", "export interface User { id: string }\nexport async function fetchUser(id: string) {}\n")
    assert {s.name for s in ts_syms} >= {"User", "fetchUser"}

    rs_syms = extract_polyglot_symbols("lib.rs", "pub struct Engine {}\npub async fn run_engine() {}\n")
    assert {s.name for s in rs_syms} >= {"Engine", "run_engine"}

    # Test LSP JSON-RPC Content-Length framing roundtrip
    msg = {"jsonrpc": "2.0", "id": 1, "method": "initialize"}
    encoded = encode_lsp_message(msg)
    decoded = read_lsp_message(BytesIO(encoded))
    assert decoded == msg

    # Test LSPClient.diagnose_diff with mocked _query_server
    (tmp_path / "app.py").write_text("x: int = 'bad'\n", encoding="utf-8")
    diff = "diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n@@ -1,0 +1,1 @@\n+x: int = 'bad'\n"
    files = parse_unified_diff(diff)
    lsp = LSPClient(tmp_path)
    with patch("smoke_code.lsp_client.shutil.which", return_value="/usr/bin/pyright-langserver"), \
         patch.object(lsp, "_query_server", return_value=[
             ("app.py", {"severity": 1, "range": {"start": {"line": 0}}, "message": "Type 'str' cannot be assigned to 'int'"})
         ]):
        findings = lsp.diagnose_diff(files)
    assert len(findings) == 1
    assert findings[0].proof_tier == "COMPILER / LSP / SAST"
    assert findings[0].severity == "critical"


def test_git_hooks_install_and_uninstall(tmp_path):
    from smoke_code.hooks import install_git_hooks, uninstall_git_hooks

    (tmp_path / ".git" / "hooks").mkdir(parents=True)
    installed = install_git_hooks(tmp_path, hooks=["pre-commit", "pre-push"])
    assert len(installed) == 2
    assert (tmp_path / ".git" / "hooks" / "pre-commit").is_file()
    assert (tmp_path / ".git" / "hooks" / "pre-push").is_file()

    removed = uninstall_git_hooks(tmp_path)
    assert set(removed) == {"pre-commit", "pre-push"}
    assert not (tmp_path / ".git" / "hooks" / "pre-commit").exists()


def test_github_app_jwt_and_bot_token_minting(monkeypatch):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from smoke_code.github_app import create_app_jwt, get_installation_token

    # Generate an ephemeral RSA key in-memory for testing RS256 JWT signing
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")

    jwt_tok = create_app_jwt("12345", pem)
    assert jwt_tok.count(".") == 2

    monkeypatch.setenv("SMOKECODE_APP_ID", "12345")
    monkeypatch.setenv("SMOKECODE_APP_PRIVATE_KEY", pem)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("SMOKECODE_GITHUB_TOKEN", raising=False)

    with patch("smoke_code.github_app.requests.get") as mock_get, \
         patch("smoke_code.github_app.requests.post") as mock_post:
        mock_get.return_value.json.return_value = {"id": 777}
        mock_get.return_value.raise_for_status = lambda: None
        mock_post.return_value.json.return_value = {"token": "ghs_smokecode_bot_token"}
        mock_post.return_value.raise_for_status = lambda: None

        gh = GitHubPRClient(repo="shubhransh-gupta/SmokeCode")
        assert gh.token == "ghs_smokecode_bot_token"
        mock_get.assert_called_once()
        mock_post.assert_called_once()
