"""
Linked Issue Specification Checker for Smoke Code.
Parses linked GitHub issue numbers (Closes #N, Fixes #N, Resolves #N) from PR text
and verifies whether the PR diff satisfies the issue's acceptance criteria.
"""

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List

from .llm import UnifiedLLM


ISSUE_REF_RE = re.compile(
    r"(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?|ref(?:erence)?s?)\s+#(\d+)",
    re.IGNORECASE,
)


def extract_linked_issue_numbers(text: str) -> List[int]:
    """Extract unique GitHub issue numbers referenced in PR title/body."""
    if not text:
        return []
    nums = [int(m.group(1)) for m in ISSUE_REF_RE.finditer(text)]
    return list(dict.fromkeys(nums))


@dataclass
class IssueSpecResult:
    issue_number: int
    title: str
    satisfied: bool
    summary: str
    gaps: List[str] = field(default_factory=list)

    def to_markdown(self) -> str:
        badge = "✅ SATISFIED" if self.satisfied else "⚠️ GAPS DETECTED"
        lines = [f"- **Issue #{self.issue_number}** (*{self.title}*): `{badge}` — {self.summary}"]
        for g in self.gaps[:5]:
            lines.append(f"  - Missing / Unverified: {g}")
        return "\n".join(lines)


class IssueSpecChecker:
    """Evaluates whether a PR diff fulfills linked GitHub issue requirements."""

    def __init__(self, llm: UnifiedLLM):
        self.llm = llm

    def check(self, issues: List[Dict[str, Any]], diff_summary: str) -> List[IssueSpecResult]:
        if not issues:
            return []

        issue_ctx = "\n\n".join(
            f"Issue #{iss.get('number')}: {iss.get('title', '')}\n{(iss.get('body') or '')[:2000]}"
            for iss in issues[:5]
        )
        prompt = f"""
Compare the linked GitHub Issue(s) below against the PR diff summary.
Determine whether each issue's requirements / acceptance criteria are satisfied by the PR.

Linked Issues:
{issue_ctx}

PR Diff Summary:
{diff_summary[:8000]}

Respond with ONLY a JSON object:
{{
  "results": [
    {{
      "issue_number": 123,
      "title": "...",
      "satisfied": true,
      "summary": "Brief explanation",
      "gaps": ["optional missing item"]
    }}
  ]
}}
"""
        raw = self.llm.generate(
            prompt,
            system_instruction="You are a strict QA & Product Spec Auditor. Return ONLY valid JSON.",
        )
        try:
            m = re.search(r"\{.*\}", raw, re.DOTALL)
            data = json.loads(m.group(0)) if m else {}
        except Exception:
            return []

        out: List[IssueSpecResult] = []
        for item in data.get("results", []):
            if not isinstance(item, dict):
                continue
            out.append(
                IssueSpecResult(
                    issue_number=int(item.get("issue_number") or 0),
                    title=str(item.get("title") or ""),
                    satisfied=bool(item.get("satisfied", True)),
                    summary=str(item.get("summary") or ""),
                    gaps=[str(g) for g in (item.get("gaps") or []) if g],
                )
            )
        return out
