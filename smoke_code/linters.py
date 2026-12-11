"""
Polyglot Linter & SAST Hub for Smoke Code.
Auto-detects installed linters/security scanners (ruff, bandit, eslint, semgrep)
and normalizes their findings into ReviewFinding objects.
"""

import json
import shutil
import subprocess
from pathlib import Path
from typing import List, Optional, Set

from .diff_parser import DiffFile


class LinterHub:
    """Runs available external linters/SAST tools on changed files."""

    def __init__(self, repo_dir: Path, timeout: int = 25):
        self.repo_dir = repo_dir
        self.timeout = timeout

    def available_tools(self) -> List[str]:
        tools = []
        for name in ("ruff", "bandit", "eslint", "semgrep"):
            if shutil.which(name):
                tools.append(name)
        return tools

    def run_on_diff(self, diff_files: List[DiffFile]):
        """Run available linters on modified/added files and return ReviewFinding list."""
        from .reviewer import ReviewFinding  # local import to avoid circular dependency

        findings: List[ReviewFinding] = []
        py_files = [df.path for df in diff_files if df.status != "deleted" and df.path.endswith(".py")]
        js_files = [
            df.path for df in diff_files
            if df.status != "deleted" and df.path.endswith((".js", ".jsx", ".ts", ".tsx"))
        ]

        if py_files and shutil.which("ruff"):
            findings.extend(self._run_ruff(py_files, ReviewFinding))

        if py_files and shutil.which("bandit"):
            findings.extend(self._run_bandit(py_files, ReviewFinding))

        if js_files and shutil.which("eslint"):
            findings.extend(self._run_eslint(js_files, ReviewFinding))

        all_files = [df.path for df in diff_files if df.status != "deleted" and not df.is_binary]
        if all_files and shutil.which("semgrep"):
            findings.extend(self._run_semgrep(all_files, ReviewFinding))

        return findings

    def _run_cmd(self, cmd: List[str]) -> Optional[str]:
        try:
            res = subprocess.run(
                cmd,
                cwd=str(self.repo_dir),
                capture_output=True,
                text=True,
                timeout=self.timeout,
            )
            return res.stdout
        except Exception:
            return None

    def _run_ruff(self, files: List[str], finding_cls) -> list:
        out = self._run_cmd(["ruff", "check", "--output-format", "json", *files[:30]])
        if not out:
            return []
        try:
            items = json.loads(out)
        except Exception:
            return []
        results = []
        for item in items if isinstance(items, list) else []:
            fpath = item.get("filename", "")
            try:
                fpath = str(Path(fpath).resolve().relative_to(self.repo_dir.resolve()))
            except Exception:
                pass
            loc = item.get("location") or {}
            line = int(loc.get("row") or 1)
            code = item.get("code") or "RUFF"
            msg = item.get("message") or ""
            results.append(
                finding_cls(
                    file=fpath,
                    line=line,
                    severity="warning" if str(code).startswith(("F", "E9")) else "suggestion",
                    category="maintainability",
                    title=f"Ruff {code}",
                    body=msg,
                    confidence=0.95,
                    source="linter:ruff",
                )
            )
        return results

    def _run_bandit(self, files: List[str], finding_cls) -> list:
        out = self._run_cmd(["bandit", "-f", "json", "-q", *files[:30]])
        if not out:
            return []
        try:
            data = json.loads(out)
        except Exception:
            return []
        results = []
        for item in data.get("results", []):
            sev = str(item.get("issue_severity") or "MEDIUM").upper()
            mapped_sev = "critical" if sev == "HIGH" else ("warning" if sev == "MEDIUM" else "suggestion")
            results.append(
                finding_cls(
                    file=str(item.get("filename", "")),
                    line=int(item.get("line_number") or 1),
                    severity=mapped_sev,
                    category="security",
                    title=f"Bandit {item.get('test_id', '')}: {item.get('test_name', 'Security issue')}",
                    body=str(item.get("issue_text") or ""),
                    confidence=0.92,
                    source="linter:bandit",
                )
            )
        return results

    def _run_eslint(self, files: List[str], finding_cls) -> list:
        out = self._run_cmd(["eslint", "-f", "json", *files[:30]])
        if not out:
            return []
        try:
            data = json.loads(out)
        except Exception:
            return []
        results = []
        for file_entry in data if isinstance(data, list) else []:
            fpath = file_entry.get("filePath", "")
            try:
                fpath = str(Path(fpath).resolve().relative_to(self.repo_dir.resolve()))
            except Exception:
                pass
            for msg in file_entry.get("messages", []):
                sev_num = msg.get("severity", 1)
                results.append(
                    finding_cls(
                        file=fpath,
                        line=int(msg.get("line") or 1),
                        severity="warning" if sev_num == 2 else "suggestion",
                        category="maintainability",
                        title=f"ESLint {msg.get('ruleId') or 'rule'}",
                        body=str(msg.get("message") or ""),
                        confidence=0.95,
                        source="linter:eslint",
                    )
                )
        return results

    def _run_semgrep(self, files: List[str], finding_cls) -> list:
        out = self._run_cmd(["semgrep", "--json", "--quiet", *files[:30]])
        if not out:
            return []
        try:
            data = json.loads(out)
        except Exception:
            return []
        results = []
        for item in data.get("results", []):
            extra = item.get("extra") or {}
            sev = str(extra.get("severity") or "WARNING").upper()
            mapped = "critical" if sev == "ERROR" else ("warning" if sev == "WARNING" else "suggestion")
            results.append(
                finding_cls(
                    file=str(item.get("path", "")),
                    line=int((item.get("start") or {}).get("line") or 1),
                    severity=mapped,
                    category="security",
                    title=f"Semgrep: {item.get('check_id', 'rule')}",
                    body=str(extra.get("message") or ""),
                    confidence=0.93,
                    source="linter:semgrep",
                )
            )
        return results
