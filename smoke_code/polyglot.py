"""
Polyglot AST & Symbol Extractor for Smoke Code.
Uses tree-sitter-language-pack when available and provides rich built-in
extractors for 15+ languages (Python, TS/JS, Go, Rust, Java, Kotlin, Swift,
C/C++, C#, Ruby, PHP, Terraform/HCL, SQL).
"""

import ast
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple


@dataclass
class PolyglotSymbol:
    name: str
    kind: str  # "function", "class", "method", "type", "resource"
    file: str
    line: int
    signature: str
    docstring: str = ""


EXT_TO_LANG: Dict[str, str] = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".kt": "kotlin",
    ".swift": "swift",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".cs": "csharp",
    ".rb": "ruby",
    ".php": "php",
    ".tf": "hcl",
    ".sql": "sql",
}

LANG_PATTERNS: Dict[str, List[Tuple[str, re.Pattern]]] = {
    "javascript": [
        ("function", re.compile(r"^\s*(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*\(([^)]*)\)")),
        ("class", re.compile(r"^\s*(?:export\s+)?class\s+([A-Za-z_$][A-Za-z0-9_$]*)")),
        ("function", re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s+)?\([^)]*\)\s*=>")),
    ],
    "typescript": [
        ("function", re.compile(r"^\s*(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*(?:<[^>]+>)?\(([^)]*)\)")),
        ("class", re.compile(r"^\s*(?:export\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][A-Za-z0-9_$]*)")),
        ("type", re.compile(r"^\s*(?:export\s+)?(?:interface|type|enum)\s+([A-Za-z_$][A-Za-z0-9_$]*)")),
        ("function", re.compile(r"^\s*(?:export\s+)?const\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s+)?\([^)]*\)\s*=>")),
    ],
    "go": [
        ("function", re.compile(r"^\s*func\s+(?:\([^)]+\)\s*)?([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)")),
        ("type", re.compile(r"^\s*type\s+([A-Za-z_][A-Za-z0-9_]*)\s+(?:struct|interface)\b")),
    ],
    "rust": [
        ("function", re.compile(r"^\s*(?:pub(?:\([^)]+\))?\s+)?(?:async\s+)?fn\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?:<[^>]+>)?\(([^)]*)\)")),
        ("type", re.compile(r"^\s*(?:pub(?:\([^)]+\))?\s+)?(?:struct|enum|trait)\s+([A-Za-z_][A-Za-z0-9_]*)")),
    ],
    "java": [
        ("class", re.compile(r"^\s*(?:public|private|protected)?\s*(?:abstract|final)?\s*(?:class|interface|enum|record)\s+([A-Za-z_][A-Za-z0-9_]*)")),
        ("method", re.compile(r"^\s*(?:public|private|protected)\s+(?:static\s+)?[A-Za-z0-9_<>\[\]]+\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)")),
    ],
    "kotlin": [
        ("function", re.compile(r"^\s*(?:public|private|internal|override|suspend)?\s*fun\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)")),
        ("class", re.compile(r"^\s*(?:data\s+|sealed\s+|open\s+)?(?:class|interface|object)\s+([A-Za-z_][A-Za-z0-9_]*)")),
    ],
    "swift": [
        ("function", re.compile(r"^\s*(?:public|private|internal|open|override|static)?\s*func\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)")),
        ("class", re.compile(r"^\s*(?:public|private|internal|open|final)?\s*(?:class|struct|enum|protocol|actor)\s+([A-Za-z_][A-Za-z0-9_]*)")),
    ],
    "ruby": [
        ("function", re.compile(r"^\s*def\s+(?:self\.)?([A-Za-z_][A-Za-z0-9_!?=]*)")),
        ("class", re.compile(r"^\s*(?:class|module)\s+([A-Z][A-Za-z0-9_:]*)")),
    ],
    "php": [
        ("function", re.compile(r"^\s*(?:public|private|protected|static)?\s*function\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(")),
        ("class", re.compile(r"^\s*(?:abstract\s+|final\s+)?(?:class|interface|trait)\s+([A-Za-z_][A-Za-z0-9_]*)")),
    ],
    "hcl": [
        ("resource", re.compile(r'^\s*(?:resource|data|module)\s+"[^"]+"\s+"([^"]+)"')),
    ],
    "sql": [
        ("type", re.compile(r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?(?:TABLE|VIEW|FUNCTION|PROCEDURE)\s+([A-Za-z_][A-Za-z0-9_.]*)", re.IGNORECASE)),
    ],
}
LANG_PATTERNS["tsx"] = LANG_PATTERNS["typescript"]
LANG_PATTERNS["csharp"] = LANG_PATTERNS["java"]
LANG_PATTERNS["c"] = [
    ("type", re.compile(r"^\s*(?:typedef\s+)?(?:struct|enum)\s+([A-Za-z_][A-Za-z0-9_]*)")),
    ("function", re.compile(r"^[A-Za-z_][A-Za-z0-9_*\s]+\s+([A-Za-z_][A-Za-z0-9_]*)\s*\([^;]*\)\s*\{?\s*$")),
]
LANG_PATTERNS["cpp"] = LANG_PATTERNS["c"] + [
    ("class", re.compile(r"^\s*(?:class|struct|namespace)\s+([A-Za-z_][A-Za-z0-9_]*)")),
]


def detect_language(rel_path: str) -> Optional[str]:
    return EXT_TO_LANG.get(Path(rel_path).suffix.lower())


def extract_polyglot_symbols(rel_path: str, content: str) -> List[PolyglotSymbol]:
    """Extract symbols from source code across 15+ languages."""
    lang = detect_language(rel_path)
    if not lang:
        return []

    if lang == "python":
        return _extract_python(rel_path, content)

    # Optional Tree-sitter boost if tree_sitter_language_pack is installed
    ts_syms = _try_treesitter(rel_path, content, lang)
    if ts_syms is not None:
        return ts_syms

    patterns = LANG_PATTERNS.get(lang, [])
    out: List[PolyglotSymbol] = []
    for idx, line in enumerate(content.splitlines(), start=1):
        for kind, pat in patterns:
            m = pat.match(line)
            if m:
                out.append(PolyglotSymbol(m.group(1), kind, rel_path, idx, line.strip()[:120]))
                break
    return out


def _extract_python(rel_path: str, content: str) -> List[PolyglotSymbol]:
    out: List[PolyglotSymbol] = []
    try:
        tree = ast.parse(content, filename=rel_path)
    except SyntaxError:
        return out
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = [a.arg for a in node.args.args]
            sig = f"def {node.name}({', '.join(args[:8])})"
            doc = (ast.get_docstring(node) or "").splitlines()[0][:120] if ast.get_docstring(node) else ""
            out.append(PolyglotSymbol(node.name, "function", rel_path, node.lineno, sig, doc))
        elif isinstance(node, ast.ClassDef):
            doc = (ast.get_docstring(node) or "").splitlines()[0][:120] if ast.get_docstring(node) else ""
            out.append(PolyglotSymbol(node.name, "class", rel_path, node.lineno, f"class {node.name}", doc))
    return out


def _try_treesitter(rel_path: str, content: str, lang: str) -> Optional[List[PolyglotSymbol]]:
    try:
        from tree_sitter_language_pack import get_parser  # type: ignore
        parser = get_parser(lang)
    except Exception:
        return None

    tree = parser.parse(content.encode("utf-8"))
    lines = content.splitlines()
    out: List[PolyglotSymbol] = []
    target_types = {
        "function_definition", "function_declaration", "method_definition",
        "method_declaration", "class_definition", "class_declaration",
        "interface_declaration", "struct_item", "enum_item", "function_item",
    }

    def walk(node):
        if node.type in target_types:
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                name = content.encode("utf-8")[name_node.start_byte:name_node.end_byte].decode("utf-8", errors="ignore")
                ln = node.start_point[0] + 1
                sig = lines[ln - 1].strip()[:120] if 0 < ln <= len(lines) else name
                kind = "class" if "class" in node.type or "struct" in node.type or "interface" in node.type else "function"
                out.append(PolyglotSymbol(name, kind, rel_path, ln, sig))
        for child in node.children:
            walk(child)

    walk(tree.root_node)
    return out
