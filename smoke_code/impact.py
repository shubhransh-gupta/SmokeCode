"""
Cross-file Blast Radius & Dependency Impact Analyzer (beyond CodeRabbit).
Detects which downstream modules and test files depend on symbols modified in a diff.
"""

import ast
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Set

from .diff_parser import DiffFile


IGNORED_DIRS = {
    ".git", ".venv", "venv", "node_modules", "__pycache__",
    "dist", "build", ".build", ".pytest_cache", "DerivedData",
}

CODE_EXTENSIONS = {".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java", ".swift"}


@dataclass
class ImpactReport:
    changed_symbols: List[str] = field(default_factory=list)
    impacted_files: Dict[str, List[str]] = field(default_factory=dict)  # file -> matched symbols/imports
    impacted_tests: List[str] = field(default_factory=list)
    risk_level: str = "low"  # "low", "medium", "high"

    def to_markdown(self) -> str:
        if not self.impacted_files and not self.impacted_tests:
            return "No downstream cross-file dependencies impacted outside the diff."
        lines = [
            f"**Blast Radius Risk:** `{self.risk_level.upper()}` "
            f"({len(self.impacted_files)} downstream file(s), {len(self.impacted_tests)} test file(s))",
        ]
        if self.changed_symbols:
            lines.append(f"- **Modified Symbols:** {', '.join(f'`{s}`' for s in self.changed_symbols[:12])}")
        if self.impacted_tests:
            lines.append(f"- **Related Tests:** {', '.join(f'`{t}`' for t in self.impacted_tests[:10])}")
        if self.impacted_files:
            lines.append("- **Downstream Callers / Importers:**")
            for fpath, syms in list(self.impacted_files.items())[:10]:
                lines.append(f"  - `{fpath}` (references: {', '.join(f'`{s}`' for s in syms[:5])})")
        return "\n".join(lines)


class ImpactAnalyzer:
    """Analyzes cross-file symbol & import blast radius for a set of changed files."""

    def __init__(self, repo_dir: Path):
        self.repo_dir = repo_dir

    def analyze(self, diff_files: List[DiffFile]) -> ImpactReport:
        changed_paths = {df.path for df in diff_files if df.status != "deleted"}
        if not changed_paths:
            return ImpactReport()

        changed_symbols = self._extract_changed_symbols(diff_files)
        module_stems = {Path(p).stem for p in changed_paths if Path(p).stem not in ("__init__", "index")}

        search_terms: Set[str] = set(changed_symbols) | module_stems
        # Filter out overly short/generic names
        search_terms = {t for t in search_terms if len(t) >= 3 and t not in ("main", "test", "init", "util", "utils")}

        if not search_terms:
            return ImpactReport(changed_symbols=sorted(changed_symbols))

        pattern = re.compile(r"\b(" + "|".join(re.escape(t) for t in sorted(search_terms)) + r")\b")

        impacted_files: Dict[str, List[str]] = {}
        impacted_tests: List[str] = []

        for rel_path in self._iter_code_files():
            if rel_path in changed_paths:
                continue
            fp = self.repo_dir / rel_path
            try:
                text = fp.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue

            matches = sorted(set(pattern.findall(text)))
            if matches:
                if self._is_test_file(rel_path):
                    impacted_tests.append(rel_path)
                else:
                    impacted_files[rel_path] = matches

        total_hits = len(impacted_files) + len(impacted_tests)
        if total_hits >= 8:
            risk = "high"
        elif total_hits >= 3:
            risk = "medium"
        else:
            risk = "low"

        return ImpactReport(
            changed_symbols=sorted(changed_symbols),
            impacted_files=impacted_files,
            impacted_tests=sorted(impacted_tests),
            risk_level=risk,
        )

    def _extract_changed_symbols(self, diff_files: List[DiffFile]) -> Set[str]:
        symbols: Set[str] = set()
        for df in diff_files:
            fp = self.repo_dir / df.path
            changed_lines = df.commentable_lines
            if df.path.endswith(".py") and fp.is_file():
                try:
                    tree = ast.parse(fp.read_text(encoding="utf-8", errors="ignore"))
                    for node in ast.walk(tree):
                        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                            start = node.lineno
                            end = getattr(node, "end_lineno", start) or start
                            if any(start <= ln <= end for ln in changed_lines):
                                if not node.name.startswith("_"):
                                    symbols.add(node.name)
                except Exception:
                    pass
            # Fallback / non-Python: scan hunk headers & added lines for def/function/class
            for hunk in df.hunks:
                for dl in hunk.lines:
                    if dl.kind == "+":
                        m = re.search(r"\b(?:def|class|function|func|const|export\s+(?:function|class|const))\s+([A-Za-z_][A-Za-z0-9_]*)", dl.content)
                        if m:
                            symbols.add(m.group(1))
        return symbols

    def _iter_code_files(self) -> List[str]:
        files: List[str] = []
        for root, dirs, filenames in os.walk(self.repo_dir):
            dirs[:] = [d for d in dirs if d not in IGNORED_DIRS]
            for fn in filenames:
                if Path(fn).suffix in CODE_EXTENSIONS:
                    rel = os.path.relpath(os.path.join(root, fn), self.repo_dir)
                    files.append(rel)
        return files[:500]

    @staticmethod
    def _is_test_file(rel_path: str) -> bool:
        name = Path(rel_path).name.lower()
        parts = Path(rel_path).parts
        return (
            "tests" in parts
            or "test" in parts
            or name.startswith("test_")
            or name.endswith("_test.py")
            or name.endswith("_test.go")
            or ".test." in name
            or ".spec." in name
        )
