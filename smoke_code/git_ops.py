"""
Git operations wrapper for Smoke Code.
"""

import subprocess
from pathlib import Path
from typing import List, Optional, Tuple


class GitRepo:
    """Helper for git repository manipulation and diff extraction."""

    def __init__(self, repo_path: Path):
        self.repo_path = repo_path

    def _run(self, args: list) -> Tuple[int, str, str]:
        res = subprocess.run(
            ["git"] + args,
            cwd=str(self.repo_path),
            capture_output=True,
            text=True,
        )
        return res.returncode, res.stdout, res.stderr

    def is_git_repo(self) -> bool:
        code, out, _ = self._run(["rev-parse", "--is-inside-work-tree"])
        return code == 0 and "true" in out

    def get_current_branch(self) -> str:
        code, out, _ = self._run(["rev-parse", "--abbrev-ref", "HEAD"])
        return out.strip() if code == 0 else "HEAD"

    def get_head_sha(self) -> str:
        code, out, _ = self._run(["rev-parse", "HEAD"])
        return out.strip() if code == 0 else ""

    def get_diff(self, base: Optional[str] = None, staged: bool = False) -> str:
        """Return unified diff for working tree, staged changes, or against a base ref."""
        if staged:
            code, out, _ = self._run(["diff", "--cached", "-U3"])
            return out if code == 0 else ""
        if base:
            # Try three-dot merge-base diff first, fallback to two-dot
            code, out, _ = self._run(["diff", f"{base}...HEAD", "-U3"])
            if code != 0:
                code, out, _ = self._run(["diff", base, "-U3"])
            return out if code == 0 else ""
        # Working tree (both staged and unstaged against HEAD if commits exist)
        code, out, _ = self._run(["diff", "HEAD", "-U3"])
        if code != 0:
            code, out, _ = self._run(["diff", "-U3"])
        return out if code == 0 else ""

    def get_changed_files(self, base: Optional[str] = None, staged: bool = False) -> List[str]:
        """Return list of changed file paths."""
        if staged:
            args = ["diff", "--cached", "--name-only"]
        elif base:
            args = ["diff", f"{base}...HEAD", "--name-only"]
        else:
            args = ["diff", "HEAD", "--name-only"]
        code, out, _ = self._run(args)
        if code != 0 and base:
            code, out, _ = self._run(["diff", base, "--name-only"])
        if code != 0:
            return []
        return [line.strip() for line in out.splitlines() if line.strip()]

    def create_and_checkout_branch(self, branch_name: str) -> bool:
        code, _, _ = self._run(["checkout", "-b", branch_name])
        if code != 0:
            code, _, _ = self._run(["checkout", branch_name])
        return code == 0

    def stage_all_and_commit(self, message: str) -> bool:
        self._run(["add", "-A"])
        code, _, _ = self._run(["commit", "-m", message])
        return code == 0

    def get_status(self) -> str:
        _, out, _ = self._run(["status", "--short"])
        return out
