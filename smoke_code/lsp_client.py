"""
Live Language Server Protocol (LSP) Client for Smoke Code.
Communicates over JSON-RPC 2.0 stdio with installed language servers
(pyright-langserver, typescript-language-server, gopls, rust-analyzer)
to retrieve real compiler/type diagnostics.
"""

import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .diff_parser import DiffFile


LSP_SERVERS: Dict[str, Tuple[str, List[str], str]] = {
    ".py": ("pyright", ["pyright-langserver", "--stdio"], "python"),
    ".ts": ("tsserver", ["typescript-language-server", "--stdio"], "typescript"),
    ".tsx": ("tsserver", ["typescript-language-server", "--stdio"], "typescriptreact"),
    ".js": ("tsserver", ["typescript-language-server", "--stdio"], "javascript"),
    ".jsx": ("tsserver", ["typescript-language-server", "--stdio"], "javascriptreact"),
    ".go": ("gopls", ["gopls"], "go"),
    ".rs": ("rust-analyzer", ["rust-analyzer"], "rust"),
}


def encode_lsp_message(payload: Dict[str, Any]) -> bytes:
    body = json.dumps(payload).encode("utf-8")
    header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
    return header + body


def read_lsp_message(stream) -> Optional[Dict[str, Any]]:
    headers: Dict[str, str] = {}
    while True:
        line = stream.readline()
        if not line:
            return None
        decoded = line.decode("ascii", errors="ignore").strip()
        if decoded == "":
            break
        if ":" in decoded:
            k, v = decoded.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    length = int(headers.get("content-length") or 0)
    if length <= 0:
        return None
    raw = stream.read(length)
    if not raw:
        return None
    return json.loads(raw.decode("utf-8"))


class LSPClient:
    """Collects compiler/type diagnostics from installed LSP servers."""

    def __init__(self, repo_dir: Path, timeout: float = 8.0):
        self.repo_dir = repo_dir.resolve()
        self.timeout = timeout

    def available_servers(self) -> List[str]:
        found: List[str] = []
        for _, (name, cmd, _) in LSP_SERVERS.items():
            if shutil.which(cmd[0]) and name not in found:
                found.append(name)
        return found

    def diagnose_diff(self, diff_files: List[DiffFile]) -> list:
        """Run available LSP servers on changed files and return ReviewFinding list."""
        from .reviewer import ReviewFinding

        by_server: Dict[Tuple[str, Tuple[str, ...]], List[Tuple[DiffFile, str]]] = {}
        for df in diff_files:
            if df.status == "deleted" or df.is_binary:
                continue
            ext = Path(df.path).suffix.lower()
            spec = LSP_SERVERS.get(ext)
            if not spec:
                continue
            name, cmd, lang_id = spec
            if not shutil.which(cmd[0]):
                continue
            key = (name, tuple(cmd))
            by_server.setdefault(key, []).append((df, lang_id))

        findings: List[ReviewFinding] = []
        for (srv_name, cmd_tuple), file_items in by_server.items():
            diags = self._query_server(list(cmd_tuple), file_items)
            for rel_path, d in diags:
                sev_num = int(d.get("severity") or 3)
                if sev_num > 2:
                    continue  # skip hints/info
                line = int(((d.get("range") or {}).get("start") or {}).get("line") or 0) + 1
                msg = str(d.get("message") or "").strip()
                code = d.get("code") or ""
                findings.append(
                    ReviewFinding(
                        file=rel_path,
                        line=line,
                        severity="critical" if sev_num == 1 else "warning",
                        category="bug",
                        title=f"LSP ({srv_name}) {code}".strip(),
                        body=msg,
                        confidence=0.98,
                        source=f"lsp:{srv_name}",
                        proof_tier="COMPILER / LSP / SAST",
                    )
                )
        return findings

    def _query_server(
        self,
        cmd: List[str],
        file_items: List[Tuple[DiffFile, str]],
    ) -> List[Tuple[str, Dict[str, Any]]]:
        collected: List[Tuple[str, Dict[str, Any]]] = []
        uri_to_rel: Dict[str, str] = {}
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(self.repo_dir),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            return collected

        try:
            assert proc.stdin and proc.stdout
            root_uri = self.repo_dir.as_uri()
            proc.stdin.write(encode_lsp_message({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"processId": None, "rootUri": root_uri, "capabilities": {}},
            }))
            proc.stdin.flush()

            deadline = time.monotonic() + self.timeout
            while time.monotonic() < deadline:
                msg = read_lsp_message(proc.stdout)
                if msg and msg.get("id") == 1:
                    break

            proc.stdin.write(encode_lsp_message({"jsonrpc": "2.0", "method": "initialized", "params": {}}))
            for df, lang_id in file_items[:15]:
                fp = self.repo_dir / df.path
                if not fp.is_file():
                    continue
                uri = fp.resolve().as_uri()
                uri_to_rel[uri] = df.path
                proc.stdin.write(encode_lsp_message({
                    "jsonrpc": "2.0",
                    "method": "textDocument/didOpen",
                    "params": {
                        "textDocument": {
                            "uri": uri,
                            "languageId": lang_id,
                            "version": 1,
                            "text": fp.read_text(encoding="utf-8", errors="ignore"),
                        }
                    },
                }))
            proc.stdin.flush()

            diag_deadline = time.monotonic() + min(4.0, self.timeout)
            seen_uris = set()
            while time.monotonic() < diag_deadline and len(seen_uris) < len(uri_to_rel):
                msg = read_lsp_message(proc.stdout)
                if not msg:
                    break
                if msg.get("method") == "textDocument/publishDiagnostics":
                    params = msg.get("params") or {}
                    uri = params.get("uri", "")
                    if uri in uri_to_rel:
                        seen_uris.add(uri)
                        for d in params.get("diagnostics") or []:
                            collected.append((uri_to_rel[uri], d))

            proc.stdin.write(encode_lsp_message({"jsonrpc": "2.0", "id": 2, "method": "shutdown", "params": None}))
            proc.stdin.write(encode_lsp_message({"jsonrpc": "2.0", "method": "exit"}))
            proc.stdin.flush()
        except Exception:
            pass
        finally:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                proc.kill()

        return collected
