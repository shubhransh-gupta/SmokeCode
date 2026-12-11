"""
Automatic Unit Test Generator & Verifier for Smoke Code (beyond CodeRabbit).
Generates runnable tests for changed files and verifies them with TestRunner.
"""

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

from .diff_parser import DiffFile, parse_unified_diff
from .llm import UnifiedLLM
from .runner import TestRunner


@dataclass
class TestGenResult:
    __test__ = False
    generated_files: List[str]
    verified: bool
    test_command: str
    test_output: str


class AutoTestGenerator:
    """Generates and executes unit tests for changed code in a diff."""

    def __init__(self, repo_dir: Path, llm: UnifiedLLM, runner: TestRunner):
        self.repo_dir = repo_dir
        self.llm = llm
        self.runner = runner

    def generate_and_verify(
        self,
        diff_text: str,
        on_step=None,
    ) -> TestGenResult:
        def log(msg: str):
            if on_step:
                on_step(msg)

        diff_files = parse_unified_diff(diff_text)
        source_files = [
            df for df in diff_files
            if df.status != "deleted" and not self._is_test_file(df.path) and not df.is_binary
        ]

        if not source_files:
            cmd = self.runner.detect_test_command()
            return TestGenResult(generated_files=[], verified=True, test_command=cmd, test_output="No source changes to test.")

        file_contexts: Dict[str, str] = {}
        for df in source_files[:5]:
            fp = self.repo_dir / df.path
            if fp.is_file():
                content = fp.read_text(encoding="utf-8", errors="ignore")
                file_contexts[df.path] = content[:10000]

        diff_summary = "\n\n".join(df.format_numbered_diff(max_lines=120) for df in source_files[:5])
        test_cmd = self.runner.detect_test_command()

        log(f"Generating unit tests for {len(file_contexts)} changed file(s)...")
        prompt = f"""
You are a senior QA & Test Automation Engineer.
Generate focused, runnable unit tests covering the new/modified logic and edge cases in these changed files.

Detected test runner: `{test_cmd}`

Diff:
{diff_summary}

Full source files:
{json.dumps(file_contexts, indent=2)}

Respond with ONLY a JSON object mapping relative test file paths to complete, valid test file contents.
Example:
{{
  "tests/test_smoke_generated.py": "import pytest\\n..."
}}
"""
        raw = self.llm.generate(
            prompt,
            system_instruction="Return ONLY valid JSON mapping test file paths to runnable test code.",
        )

        generated: Dict[str, str] = {}
        try:
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            if match:
                parsed = json.loads(match.group(0))
                if isinstance(parsed, dict):
                    generated = {str(k): str(v) for k, v in parsed.items() if isinstance(v, str)}
        except Exception as e:
            log(f"Failed to parse generated tests JSON: {e}")

        if not generated:
            return TestGenResult(generated_files=[], verified=False, test_command=test_cmd, test_output="No tests generated.")

        written_paths: List[str] = []
        for rel_path, code in generated.items():
            target = self.repo_dir / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(code, encoding="utf-8")
            written_paths.append(rel_path)
            log(f"Wrote generated test file: {rel_path}")

        log(f"Running `{test_cmd}` to verify generated tests...")
        res = self.runner.run_tests(test_cmd)
        return TestGenResult(
            generated_files=written_paths,
            verified=res.passed,
            test_command=test_cmd,
            test_output=res.output_summary,
        )

    @staticmethod
    def _is_test_file(rel_path: str) -> bool:
        name = Path(rel_path).name.lower()
        parts = Path(rel_path).parts
        return (
            "tests" in parts
            or "test" in parts
            or name.startswith("test_")
            or name.endswith("_test.py")
            or ".test." in name
            or ".spec." in name
        )
