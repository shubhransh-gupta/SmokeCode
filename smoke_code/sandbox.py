"""
Ephemeral Sandbox Runner & Adversarial Proof Engine for Smoke Code.
Runs untrusted code and bug reproducers in an isolated Docker container
(when available) or an ephemeral isolated directory copy, leaving the user's
working tree untouched.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional, Tuple


IGNORED_COPY_NAMES = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", "dist", "build"}


@dataclass
class SandboxResult:
    passed: bool
    exit_code: int
    stdout: str
    stderr: str
    mode: str  # "docker" or "isolated-fs"
    duration_sec: float = 0.0

    @property
    def output_summary(self) -> str:
        combined = (self.stdout + "\n" + self.stderr).strip()
        return "\n".join(combined.splitlines()[-20:]) if combined else "No output"


class SandboxRunner:
    """Executes commands and adversarial reproducers in an isolated sandbox."""

    def __init__(
        self,
        repo_dir: Path,
        mode: str = "auto",
        docker_image: str = "python:3.11-slim",
        timeout: int = 30,
    ):
        self.repo_dir = repo_dir.resolve()
        self.mode = mode
        self.docker_image = docker_image
        self.timeout = timeout

    def docker_available(self) -> bool:
        if not shutil.which("docker"):
            return False
        try:
            res = subprocess.run(["docker", "info"], capture_output=True, timeout=5)
            return res.returncode == 0
        except Exception:
            return False

    def _effective_mode(self) -> str:
        if self.mode == "docker":
            return "docker"
        if self.mode in ("worktree", "isolated-fs", "local"):
            return "isolated-fs"
        return "docker" if self.docker_available() else "isolated-fs"

    def run_command(
        self,
        command: str,
        extra_files: Optional[Dict[str, str]] = None,
    ) -> SandboxResult:
        """Run a command inside an isolated sandbox copy of repo_dir."""
        eff_mode = self._effective_mode()
        start = time.monotonic()

        with tempfile.TemporaryDirectory(prefix="smokecode-sandbox-") as tmp:
            sandbox_dir = Path(tmp) / "repo"
            shutil.copytree(
                self.repo_dir,
                sandbox_dir,
                ignore=shutil.ignore_patterns(*IGNORED_COPY_NAMES),
                dirs_exist_ok=True,
            )

            if extra_files:
                for rel_path, content in extra_files.items():
                    target = sandbox_dir / rel_path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(content, encoding="utf-8")

            if eff_mode == "docker":
                res = self._run_in_docker(sandbox_dir, command)
            else:
                res = self._run_in_isolated_dir(sandbox_dir, command)

            res.duration_sec = round(time.monotonic() - start, 3)
            return res

    def _run_in_docker(self, sandbox_dir: Path, command: str) -> SandboxResult:
        cmd = [
            "docker", "run", "--rm",
            "--network=none",
            "--memory=512m",
            "--cpus=1",
            "-v", f"{sandbox_dir}:/workspace",
            "-w", "/workspace",
            self.docker_image,
            "sh", "-c", command,
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=self.timeout)
            return SandboxResult(
                passed=(proc.returncode == 0),
                exit_code=proc.returncode,
                stdout=proc.stdout,
                stderr=proc.stderr,
                mode="docker",
            )
        except subprocess.TimeoutExpired:
            return SandboxResult(False, -1, "", f"Timed out after {self.timeout}s", "docker")
        except Exception as e:
            return SandboxResult(False, -1, "", str(e), "docker")

    def _run_in_isolated_dir(self, sandbox_dir: Path, command: str) -> SandboxResult:
        env = os.environ.copy()
        py_bin = str(Path(sys.executable).parent)
        env["PATH"] = f"{py_bin}:{env.get('PATH', '')}"
        env["PYTHONPATH"] = f"{sandbox_dir}:{env.get('PYTHONPATH', '')}" if env.get("PYTHONPATH") else str(sandbox_dir)
        try:
            proc = subprocess.run(
                command,
                cwd=str(sandbox_dir),
                shell=True,
                capture_output=True,
                text=True,
                timeout=self.timeout,
                env=env,
            )
            return SandboxResult(
                passed=(proc.returncode == 0),
                exit_code=proc.returncode,
                stdout=proc.stdout,
                stderr=proc.stderr,
                mode="isolated-fs",
            )
        except subprocess.TimeoutExpired:
            return SandboxResult(False, -1, "", f"Timed out after {self.timeout}s", "isolated-fs")
        except Exception as e:
            return SandboxResult(False, -1, "", str(e), "isolated-fs")

    def prove_finding(self, finding, llm) -> Tuple[bool, str]:
        """
        Adversarially attempt to reproduce a finding in the sandbox.
        Returns (proven, evidence_text).
        """
        fp = self.repo_dir / finding.file
        file_snippet = fp.read_text(encoding="utf-8", errors="ignore")[:6000] if fp.is_file() else ""

        prompt = f"""
Write a minimal standalone reproducer script that triggers this bug/issue and exits with a non-zero exit code (e.g. raises an AssertionError or uncaught exception) ONLY if the bug exists.

File: {finding.file}:{finding.line}
Issue: {finding.title} — {finding.body}

File contents:
{file_snippet}

Respond with ONLY JSON:
{{"filename": "_smoke_repro.py", "command": "python3 _smoke_repro.py", "code": "..."}}
"""
        try:
            raw = llm.generate(prompt, system_instruction="Return ONLY valid JSON for a minimal bug reproducer.")
            m = re.search(r"\{.*\}", raw, re.DOTALL)
            spec = json.loads(m.group(0)) if m else {}
        except Exception:
            return False, ""

        filename = str(spec.get("filename") or "_smoke_repro.py")
        command = str(spec.get("command") or f"{sys.executable} {filename}")
        code = str(spec.get("code") or "")
        if not code.strip():
            return False, ""

        # If python3 is used, prefer current python executable in isolated-fs mode
        if command.startswith("python3 "):
            command = f"{sys.executable} {command[len('python3 '):]}"
        elif command.startswith("python "):
            command = f"{sys.executable} {command[len('python '):]}"

        res = self.run_command(command, extra_files={filename: code})
        if not res.passed and res.exit_code != -1:
            return True, res.output_summary
        return False, ""
