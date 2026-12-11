"""
Codebase Symbol Indexer & Context Retriever (Symbol RAG) for Smoke Code.
Indexes functions, classes, and methods across the repository and injects
external definitions referenced inside a PR diff into the review context.
"""

import ast
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Set

from .diff_parser import DiffFile
from .polyglot import EXT_TO_LANG, extract_polyglot_symbols


IGNORED_DIRS = {
    ".git", ".venv", "venv", "node_modules", "__pycache__",
    "dist", "build", ".build", ".pytest_cache", "DerivedData",
}

CODE_EXTENSIONS = set(EXT_TO_LANG.keys())

REGEX_SYMBOL_PATTERNS = [
    re.compile(r"^\s*(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)"),
    re.compile(r"^\s*(?:export\s+)?class\s+([A-Za-z_][A-Za-z0-9_]*)"),
    re.compile(r"^\s*func\s+(?:\([^)]+\)\s*)?([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)"),
    re.compile(r"^\s*(?:pub\s+)?(?:async\s+)?fn\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)"),
]

IDENT_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]{2,})\b")


@dataclass
class SymbolEntry:
    name: str
    kind: str  # "function", "class", "method"
    file: str
    line: int
    signature: str
    docstring: str = ""


class SymbolIndex:
    """Lightweight repository-wide symbol index for cross-file RAG context."""

    def __init__(self, repo_dir: Path):
        self.repo_dir = repo_dir
        self.symbols: Dict[str, List[SymbolEntry]] = {}

    def build(self, max_files: int = 400) -> "SymbolIndex":
        self.symbols.clear()
        count = 0
        for root, dirs, filenames in os.walk(self.repo_dir):
            dirs[:] = [d for d in dirs if d not in IGNORED_DIRS]
            for fn in filenames:
                if count >= max_files:
                    return self
                ext = Path(fn).suffix
                if ext not in CODE_EXTENSIONS:
                    continue
                full = Path(root) / fn
                rel = os.path.relpath(full, self.repo_dir)
                count += 1
                try:
                    text = full.read_text(encoding="utf-8", errors="ignore")
                except Exception:
                    continue
                for sym in extract_polyglot_symbols(rel, text):
                    self._add(SymbolEntry(sym.name, sym.kind, sym.file, sym.line, sym.signature, sym.docstring))
        return self

    def _add(self, entry: SymbolEntry) -> None:
        self.symbols.setdefault(entry.name, []).append(entry)

    def _index_python(self, rel_path: str, content: str) -> None:
        try:
            tree = ast.parse(content, filename=rel_path)
        except SyntaxError:
            return
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                args = [a.arg for a in node.args.args]
                sig = f"def {node.name}({', '.join(args[:8])})"
                doc = (ast.get_docstring(node) or "").splitlines()[0][:120] if ast.get_docstring(node) else ""
                self._add(SymbolEntry(node.name, "function", rel_path, node.lineno, sig, doc))
            elif isinstance(node, ast.ClassDef):
                sig = f"class {node.name}"
                doc = (ast.get_docstring(node) or "").splitlines()[0][:120] if ast.get_docstring(node) else ""
                self._add(SymbolEntry(node.name, "class", rel_path, node.lineno, sig, doc))

    def _index_regex(self, rel_path: str, content: str) -> None:
        for idx, line in enumerate(content.splitlines(), start=1):
            for pat in REGEX_SYMBOL_PATTERNS:
                m = pat.match(line)
                if m:
                    name = m.group(1)
                    sig = line.strip()[:120]
                    self._add(SymbolEntry(name, "symbol", rel_path, idx, sig))
                    break

    def resolve_diff_context(self, diff_files: List[DiffFile], max_entries: int = 20) -> str:
        """
        Find external symbol definitions referenced inside the diff and return
        a concise context block for the LLM reviewer.
        """
        if not self.symbols:
            self.build()

        changed_paths = {df.path for df in diff_files}
        referenced: Set[str] = set()
        for df in diff_files:
            for hunk in df.hunks:
                for dl in hunk.lines:
                    if dl.kind in ("+", " "):
                        referenced.update(IDENT_RE.findall(dl.content))

        entries: List[SymbolEntry] = []
        seen_keys: Set[tuple] = set()
        for ident in sorted(referenced):
            for sym in self.symbols.get(ident, []):
                if sym.file in changed_paths:
                    continue
                key = (sym.file, sym.line, sym.name)
                if key not in seen_keys:
                    seen_keys.add(key)
                    entries.append(sym)
                if len(entries) >= max_entries:
                    break
            if len(entries) >= max_entries:
                break

        if not entries:
            return ""

        lines = []
        for e in entries:
            doc_part = f" — {e.docstring}" if e.docstring else ""
            lines.append(f"- `{e.file}:{e.line}` `{e.signature}`{doc_part}")
        return "\n".join(lines)
