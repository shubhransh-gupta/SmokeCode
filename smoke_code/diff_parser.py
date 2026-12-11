"""
Unified git diff parser with exact line-number mapping for inline PR comments.
"""

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set


HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")


@dataclass
class DiffLine:
    kind: str  # "+", "-", " "
    content: str
    old_line: Optional[int]
    new_line: Optional[int]


@dataclass
class DiffHunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    header: str
    lines: List[DiffLine] = field(default_factory=list)


@dataclass
class DiffFile:
    old_path: str
    new_path: str
    status: str  # "added", "modified", "deleted", "renamed"
    hunks: List[DiffHunk] = field(default_factory=list)
    additions: int = 0
    deletions: int = 0
    is_binary: bool = False

    @property
    def path(self) -> str:
        return self.new_path if self.new_path != "/dev/null" else self.old_path

    @property
    def commentable_lines(self) -> Set[int]:
        """Set of 1-based new-file line numbers present in diff hunks (valid for GitHub inline comments)."""
        lines: Set[int] = set()
        for hunk in self.hunks:
            for dl in hunk.lines:
                if dl.kind in ("+", " ") and dl.new_line is not None:
                    lines.add(dl.new_line)
        return lines

    def nearest_commentable_line(self, target_line: int) -> Optional[int]:
        """Return target_line if commentable, else the closest commentable line in this file."""
        valid = self.commentable_lines
        if not valid:
            return None
        if target_line in valid:
            return target_line
        return min(valid, key=lambda ln: abs(ln - target_line))

    def format_numbered_diff(self, max_lines: int = 300) -> str:
        """Format diff with explicit [L<new_line>] markers for accurate LLM line citations."""
        out: List[str] = [f"=== {self.path} ({self.status}, +{self.additions}/-{self.deletions}) ==="]
        if self.is_binary:
            out.append("[binary file]")
            return "\n".join(out)

        count = 0
        for hunk in self.hunks:
            out.append(f"@@ -{hunk.old_start},{hunk.old_count} +{hunk.new_start},{hunk.new_count} @@{hunk.header}")
            for dl in hunk.lines:
                if count >= max_lines:
                    out.append("... [diff truncated] ...")
                    return "\n".join(out)
                if dl.kind == "+":
                    out.append(f"[L{dl.new_line}] +{dl.content}")
                elif dl.kind == "-":
                    out.append(f"[OLD {dl.old_line}] -{dl.content}")
                else:
                    out.append(f"[L{dl.new_line}]  {dl.content}")
                count += 1
        return "\n".join(out)


def parse_unified_diff(diff_text: str) -> List[DiffFile]:
    """Parse a unified diff string into a list of DiffFile objects."""
    if not diff_text or not diff_text.strip():
        return []

    files: List[DiffFile] = []
    current_file: Optional[DiffFile] = None
    current_hunk: Optional[DiffHunk] = None
    old_ln = 0
    new_ln = 0

    for raw_line in diff_text.splitlines():
        if raw_line.startswith("diff --git "):
            if current_file is not None:
                files.append(current_file)
            parts = raw_line.split()
            old_p = parts[2][2:] if len(parts) >= 3 and parts[2].startswith("a/") else "unknown"
            new_p = parts[3][2:] if len(parts) >= 4 and parts[3].startswith("b/") else old_p
            current_file = DiffFile(old_path=old_p, new_path=new_p, status="modified")
            current_hunk = None
            continue

        if current_file is None:
            continue

        if raw_line.startswith("new file mode"):
            current_file.status = "added"
            continue
        if raw_line.startswith("deleted file mode"):
            current_file.status = "deleted"
            continue
        if raw_line.startswith("rename from "):
            current_file.status = "renamed"
            current_file.old_path = raw_line[len("rename from "):].strip()
            continue
        if raw_line.startswith("rename to "):
            current_file.new_path = raw_line[len("rename to "):].strip()
            continue
        if raw_line.startswith("Binary files ") or raw_line == "GIT binary patch":
            current_file.is_binary = True
            continue
        if raw_line.startswith("--- "):
            p = raw_line[4:].strip()
            if p == "/dev/null":
                current_file.status = "added"
            elif p.startswith("a/"):
                current_file.old_path = p[2:]
            continue
        if raw_line.startswith("+++ "):
            p = raw_line[4:].strip()
            if p == "/dev/null":
                current_file.status = "deleted"
                current_file.new_path = "/dev/null"
            elif p.startswith("b/"):
                current_file.new_path = p[2:]
            continue

        hunk_match = HUNK_HEADER_RE.match(raw_line)
        if hunk_match:
            old_start = int(hunk_match.group(1))
            old_count = int(hunk_match.group(2) or "1")
            new_start = int(hunk_match.group(3))
            new_count = int(hunk_match.group(4) or "1")
            header = hunk_match.group(5) or ""
            current_hunk = DiffHunk(
                old_start=old_start,
                old_count=old_count,
                new_start=new_start,
                new_count=new_count,
                header=header,
            )
            current_file.hunks.append(current_hunk)
            old_ln = old_start
            new_ln = new_start
            continue

        if current_hunk is not None:
            if raw_line.startswith("+"):
                current_hunk.lines.append(DiffLine("+", raw_line[1:], None, new_ln))
                current_file.additions += 1
                new_ln += 1
            elif raw_line.startswith("-"):
                current_hunk.lines.append(DiffLine("-", raw_line[1:], old_ln, None))
                current_file.deletions += 1
                old_ln += 1
            elif raw_line.startswith("\\"):
                # "\ No newline at end of file"
                continue
            else:
                content = raw_line[1:] if raw_line.startswith(" ") else raw_line
                current_hunk.lines.append(DiffLine(" ", content, old_ln, new_ln))
                old_ln += 1
                new_ln += 1

    if current_file is not None:
        files.append(current_file)

    return files
