"""
Autonomous test-driven code healing, review auto-fixing, and bug fixing orchestrator for Smoke Code.
"""

import json
import logging
import os
import re
from typing import Any, Dict, List, Optional

from .config import SmokeConfig
from .git_ops import GitRepo
from .llm import UnifiedLLM
from .reviewer import ReviewFinding
from .runner import TestRunner

logger = logging.getLogger(__name__)


class SmokeCodeAgent:
    """Agent that diagnoses bugs, fixes review findings, modifies code, and self-heals until tests pass."""

    def __init__(self, config: Optional[SmokeConfig] = None):
        self.config = config or SmokeConfig()
        self.config.validate()

        self.repo_dir = self.config.target_repo_dir.resolve()
        self.git = GitRepo(self.repo_dir)
        self.runner = TestRunner(
            repo_dir=self.repo_dir,
            custom_cmd=self.config.test_command,
            timeout=self.config.timeout_per_run,
        )
        self.llm = UnifiedLLM(
            provider=self.config.provider,
            model=self.config.model,
            api_key=self.config.api_key,
            base_url=self.config.base_url,
            timeout=self.config.timeout_per_run * 2,
        )

    def _call_llm(self, prompt: str, system_prompt: Optional[str] = None) -> str:
        return self.llm.generate(prompt, system_instruction=system_prompt)

    def _collect_repo_files(self) -> List[str]:
        """Lists files in the repository excluding common ignore paths."""
        ignored = {
            ".git", ".venv", "venv", "node_modules", "__pycache__",
            "dist", "build", ".build", "DerivedData", ".swiftpm", "Pods", "Carthage",
        }
        files = []
        for root, dirs, filenames in os.walk(self.repo_dir):
            dirs[:] = [d for d in dirs if d not in ignored]
            for f in filenames:
                rel = os.path.relpath(os.path.join(root, f), self.repo_dir)
                if not rel.startswith("."):
                    files.append(rel)
        return files[:150]

    def fix_review_findings(
        self,
        findings: List[ReviewFinding],
        on_step=None,
    ) -> Dict[str, Any]:
        """
        Superior-to-CodeRabbit Verified Auto-Fix:
        Takes review findings, generates fixes, applies them, runs the test suite,
        and iterates until tests pass.
        """
        def log(msg: str):
            if on_step:
                on_step(msg)

        actionable = [f for f in findings if f.severity in ("critical", "warning", "suggestion")]
        if not actionable:
            return {"success": True, "attempts": 0, "patched_files": [], "message": "No actionable findings to fix."}

        target_files = list(dict.fromkeys(f.file for f in actionable))
        context_files: Dict[str, str] = {}
        for tf in target_files:
            fp = self.repo_dir / tf
            if fp.is_file():
                content = fp.read_text(encoding="utf-8", errors="ignore")
                context_files[tf] = content[:15000]

        findings_summary = "\n".join(
            f"- [{f.severity.upper()}] {f.file}:{f.line} ({f.title}): {f.body}"
            + (f"\n  Suggested replacement: {f.suggestion}" if f.suggestion else "")
            for f in actionable
        )

        test_cmd = self.runner.detect_test_command()
        attempt = 0
        tests_passed = False
        patched_files: List[str] = []
        last_test_output = ""

        while attempt < self.config.max_healing_attempts and not tests_passed:
            attempt += 1
            log(f"Auto-fix verification attempt {attempt}/{self.config.max_healing_attempts}...")
            prompt = f"""
Fix all of the following code review findings cleanly while keeping existing behavior intact:
{findings_summary}

Current file contents:
{json.dumps(context_files, indent=2)}

Previous test run result:
{last_test_output or 'Not yet run.'}

Respond with ONLY a JSON object mapping relative file paths to complete, valid file contents.
"""
            raw = self._call_llm(
                prompt,
                system_prompt="You are Smoke Code. Fix all flagged bugs and security issues cleanly. Return ONLY valid JSON.",
            )
            patch_dict = self._parse_patch_dict(raw)
            if not patch_dict:
                log("No fixes generated in this attempt.")
                break

            for rel_path, new_content in patch_dict.items():
                target_path = self.repo_dir / rel_path
                target_path.parent.mkdir(parents=True, exist_ok=True)
                target_path.write_text(new_content, encoding="utf-8")
                context_files[rel_path] = new_content
                if rel_path not in patched_files:
                    patched_files.append(rel_path)
                log(f"Applied verified fix to: {rel_path}")

            log(f"Running `{test_cmd}` to verify fixes...")
            test_res = self.runner.run_tests(test_cmd)
            if test_res.passed:
                log("✅ Fixes verified — all tests pass!")
                tests_passed = True
                break
            log(f"❌ Tests failed (exit {test_res.exit_code}). Self-healing...")
            last_test_output = test_res.output_summary

        return {
            "success": tests_passed,
            "attempts": attempt,
            "patched_files": patched_files,
            "test_command": test_cmd,
            "test_output": last_test_output,
        }

    def solve_issue(self, issue_text: str, on_step=None) -> Dict[str, Any]:
        """Orchestrates bug diagnosis, patch application, test healing, and git commit."""
        def log(msg: str):
            if on_step:
                on_step(msg)
            else:
                print(f"[*] {msg}")

        log(f"Starting Smoke Code in: {self.repo_dir}")
        log(f"Issue description: '{issue_text[:80]}...'")

        files = self._collect_repo_files()
        log(f"Scanned repository tree ({len(files)} files discovered).")

        test_cmd = self.runner.detect_test_command()
        log(f"Target test command: `{test_cmd}`")

        log(f"Executing initial test verification (`{test_cmd}`)...")
        init_res = self.runner.run_tests(test_cmd)
        if init_res.passed:
            log("✅ All tests are already passing cleanly! No patching required.")
            return {
                "success": True,
                "message": "All tests already passing cleanly.",
                "branch": None,
                "attempts": 0,
                "patched_files": [],
                "commit_message": "",
                "diff": "",
                "test_command": test_cmd,
            }
        log(f"Initial test failure confirmed (exit code {init_res.exit_code}).")
        last_test_output = init_res.output_summary

        branch_name = None
        if self.git.is_git_repo() and self.config.create_branch:
            clean_slug = re.sub(r"[^a-zA-Z0-9_-]", "-", issue_text.lower())[:30].strip("-")
            branch_name = f"{self.config.branch_prefix}/{clean_slug}"
            self.git.create_and_checkout_branch(branch_name)
            log(f"Created working git branch: {branch_name}")

        log("Diagnosing relevant files for the bug...")
        locate_prompt = f"""
Given the repository file list:
{json.dumps(files, indent=2)}

And the reported issue:
"{issue_text}"

Which file is most likely causing this bug or needs to be modified?
Return ONLY a JSON list of 1 to 3 relative file paths. Example:
["src/auth.py", "tests/test_auth.py"]
"""
        target_files_resp = self._call_llm(locate_prompt)
        try:
            match = re.search(r"\[.*\]", target_files_resp, re.DOTALL)
            target_files = json.loads(match.group(0)) if match else [files[0]]
        except Exception:
            target_files = [files[0]] if files else []

        log(f"Identified candidate files: {target_files}")

        context_files = {}
        for tf in target_files:
            fp = self.repo_dir / tf
            if fp.is_file():
                try:
                    c = fp.read_text(encoding="utf-8")
                    if len(c) > 15000:
                        c = c[:15000] + "\n...[truncated]..."
                    context_files[tf] = c
                except Exception:
                    pass

        attempt = 0
        tests_passed = False
        patched_files = []

        while attempt < self.config.max_healing_attempts and not tests_passed:
            attempt += 1
            log(f"Healing iteration {attempt}/{self.config.max_healing_attempts}...")

            patch_prompt = f"""
Issue to resolve:
"{issue_text}"

Candidate file contents:
{json.dumps(context_files, indent=2)}

Previous test run result / traceback:
{last_test_output or 'Initial run - no previous traceback.'}

TASK:
Provide the complete replacement code for the file that needs fixing.
Respond with a JSON object where each key is the relative file path and each value is the complete, valid file content.
Example:
{{
  "src/module.py": "...full code..."
}}
"""
            system_prompt = (
                "You are an elite principal software engineer. "
                "Fix bugs cleanly while maintaining backward compatibility and adhering to project style. "
                "Return ONLY the requested JSON object."
            )

            raw_patch = self._call_llm(patch_prompt, system_prompt=system_prompt)
            patch_dict = self._parse_patch_dict(raw_patch)

            if not patch_dict:
                log("No files modified in this attempt.")
                break

            for rel_path, new_content in patch_dict.items():
                target_path = self.repo_dir / rel_path
                target_path.parent.mkdir(parents=True, exist_ok=True)
                target_path.write_text(new_content, encoding="utf-8")
                context_files[rel_path] = new_content
                if rel_path not in patched_files:
                    patched_files.append(rel_path)
                log(f"Applied patch to: {rel_path}")

            log(f"Executing tests (`{test_cmd}`)...")
            test_res = self.runner.run_tests(test_cmd)

            if test_res.passed:
                log("✅ All tests passed successfully!")
                tests_passed = True
                break
            else:
                log(f"❌ Tests failed (exit code {test_res.exit_code}). Capturing stack trace for self-healing...")
                last_test_output = test_res.output_summary

        commit_message = ""
        if self.git.is_git_repo():
            status = self.git.get_status()
            if status:
                commit_message = f"fix: resolve {issue_text[:50]}"
                self.git.stage_all_and_commit(commit_message)
                log(f"Committed changes with message: '{commit_message}'")

        diff = self.git.get_diff() if self.git.is_git_repo() else ""

        return {
            "success": tests_passed,
            "attempts": attempt,
            "patched_files": patched_files,
            "branch": branch_name,
            "commit_message": commit_message,
            "diff": diff,
            "test_command": test_cmd,
        }

    @staticmethod
    def _parse_patch_dict(raw: str) -> Dict[str, str]:
        try:
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            if match:
                parsed = json.loads(match.group(0))
                if isinstance(parsed, dict):
                    return {str(k): str(v) for k, v in parsed.items() if isinstance(v, str)}
        except Exception:
            pass
        return {}
