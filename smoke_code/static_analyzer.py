"""
Deterministic static & security analyzer for Smoke Code.
Runs fast AST and pattern checks on changed lines before LLM review.
"""

import ast
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Set


@dataclass
class StaticFinding:
    file: str
    line: int
    severity: str  # "critical", "warning", "suggestion", "nitpick"
    category: str  # "security", "bug", "maintainability", "style"
    title: str
    body: str
    suggestion: Optional[str] = None
    confidence: float = 0.95


SECRET_PATTERNS = [
    (re.compile(r"AKIA[0-9A-Z]{16}"), "Potential AWS Access Key ID exposed"),
    (re.compile(r"gh[pousr]_[A-Za-z0-9_]{20,}"), "Potential GitHub token exposed"),
    (re.compile(r"sk-[A-Za-z0-9]{20,}"), "Potential OpenAI / Stripe secret key exposed"),
    (re.compile(r"AIza[0-9A-Za-z\-_]{35}"), "Potential Google API key exposed"),
    (re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----"), "Private key material committed"),
    (
        re.compile(r"""(?i)(?:password|secret|api_key|apikey|token)\s*=\s*["'][^"']{8,}["']"""),
        "Hardcoded credential or secret literal",
    ),
]


class StaticAnalyzer:
    """Runs deterministic security, AST, and code-smell checks."""

    def analyze_file(
        self,
        rel_path: str,
        content: str,
        changed_lines: Optional[Set[int]] = None,
    ) -> List[StaticFinding]:
        findings: List[StaticFinding] = []
        lines = content.splitlines()

        # 1. Secret & credential scan (all languages)
        for idx, line_text in enumerate(lines, start=1):
            if changed_lines is not None and idx not in changed_lines:
                continue
            stripped = line_text.strip()
            if stripped.startswith("#") or stripped.startswith("//"):
                continue
            for pattern, msg in SECRET_PATTERNS:
                if pattern.search(line_text):
                    findings.append(
                        StaticFinding(
                            file=rel_path,
                            line=idx,
                            severity="critical",
                            category="security",
                            title=msg,
                            body=f"{msg} on line {idx}. Move secrets to environment variables or a secrets manager.",
                            confidence=0.92,
                        )
                    )
                    break

        # 2. Python AST checks
        if rel_path.endswith(".py"):
            findings.extend(self._analyze_python_ast(rel_path, content, changed_lines))

        # 3. JS / TS pattern checks
        if rel_path.endswith((".js", ".jsx", ".ts", ".tsx")):
            findings.extend(self._analyze_js_patterns(rel_path, lines, changed_lines))

        return findings

    def _analyze_python_ast(
        self,
        rel_path: str,
        content: str,
        changed_lines: Optional[Set[int]],
    ) -> List[StaticFinding]:
        findings: List[StaticFinding] = []
        try:
            tree = ast.parse(content, filename=rel_path)
        except SyntaxError as e:
            ln = e.lineno or 1
            if changed_lines is None or ln in changed_lines:
                findings.append(
                    StaticFinding(
                        file=rel_path,
                        line=ln,
                        severity="critical",
                        category="bug",
                        title="Python SyntaxError",
                        body=f"SyntaxError: {e.msg}",
                        confidence=1.0,
                    )
                )
            return findings

        for node in ast.walk(tree):
            ln = getattr(node, "lineno", None)
            if ln is None:
                continue
            if changed_lines is not None and ln not in changed_lines:
                continue

            # Bare except:
            if isinstance(node, ast.ExceptHandler) and node.type is None:
                findings.append(
                    StaticFinding(
                        file=rel_path,
                        line=ln,
                        severity="warning",
                        category="maintainability",
                        title="Bare `except:` clause",
                        body="Bare `except:` catches `KeyboardInterrupt` and `SystemExit`. Catch `Exception` instead.",
                        suggestion="except Exception:",
                        confidence=0.96,
                    )
                )

            # Mutable default arguments
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for default in list(node.args.defaults) + [d for d in node.args.kw_defaults if d is not None]:
                    if isinstance(default, (ast.List, ast.Dict, ast.Set)):
                        findings.append(
                            StaticFinding(
                                file=rel_path,
                                line=ln,
                                severity="warning",
                                category="bug",
                                title=f"Mutable default argument in `{node.name}`",
                                body="Mutable default arguments are shared across calls. Use `None` as default and initialize inside the function.",
                                confidence=0.97,
                            )
                        )
                        break

            # Dangerous calls: eval, exec, pickle.loads, subprocess shell=True
            if isinstance(node, ast.Call):
                func_name = self._call_name(node.func)
                if func_name in ("eval", "exec"):
                    findings.append(
                        StaticFinding(
                            file=rel_path,
                            line=ln,
                            severity="critical",
                            category="security",
                            title=f"Dangerous `{func_name}()` call",
                            body=f"`{func_name}()` executes arbitrary code and is a severe injection risk if inputs are untrusted.",
                            confidence=0.93,
                        )
                    )
                elif func_name in ("breakpoint", "pdb.set_trace"):
                    findings.append(
                        StaticFinding(
                            file=rel_path,
                            line=ln,
                            severity="warning",
                            category="maintainability",
                            title=f"Debugger call `{func_name}()` left in code",
                            body="Remove interactive debugger breakpoints before merging.",
                            confidence=0.99,
                        )
                    )
                elif func_name in ("pickle.loads", "pickle.load", "marshal.loads"):
                    findings.append(
                        StaticFinding(
                            file=rel_path,
                            line=ln,
                            severity="critical",
                            category="security",
                            title=f"Unsafe deserialization via `{func_name}`",
                            body="Deserializing untrusted data with pickle/marshal can lead to remote code execution. Prefer JSON.",
                            confidence=0.90,
                        )
                    )
                elif func_name.startswith("subprocess."):
                    for kw in node.keywords:
                        if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                            findings.append(
                                StaticFinding(
                                    file=rel_path,
                                    line=ln,
                                    severity="warning",
                                    category="security",
                                    title="`subprocess` called with `shell=True`",
                                    body="Passing `shell=True` risks command injection if arguments include user input. Pass a list of args instead.",
                                    confidence=0.88,
                                )
                            )

        return findings

    def _analyze_js_patterns(
        self,
        rel_path: str,
        lines: List[str],
        changed_lines: Optional[Set[int]],
    ) -> List[StaticFinding]:
        findings: List[StaticFinding] = []
        for idx, line_text in enumerate(lines, start=1):
            if changed_lines is not None and idx not in changed_lines:
                continue
            if "dangerouslySetInnerHTML" in line_text or ".innerHTML =" in line_text:
                findings.append(
                    StaticFinding(
                        file=rel_path,
                        line=idx,
                        severity="warning",
                        category="security",
                        title="Potential XSS via raw HTML injection",
                        body="Ensure HTML passed to `innerHTML` / `dangerouslySetInnerHTML` is sanitized (e.g. with DOMPurify).",
                        confidence=0.86,
                    )
                )
            elif re.search(r"\beval\s*\(", line_text):
                findings.append(
                    StaticFinding(
                        file=rel_path,
                        line=idx,
                        severity="critical",
                        category="security",
                        title="Dangerous `eval()` usage",
                        body="Avoid `eval()` as it allows arbitrary code execution.",
                        confidence=0.92,
                    )
                )
        return findings

    @staticmethod
    def _call_name(node: ast.AST) -> str:
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            parent = StaticAnalyzer._call_name(node.value)
            return f"{parent}.{node.attr}" if parent else node.attr
        return ""
