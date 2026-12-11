"""
Core AI Code Review Engine for Smoke Code.
Provides CodeRabbit-parity PR walkthroughs, Mermaid diagrams, inline committable suggestions,
map-reduce large PR chunking, symbol-RAG context, polyglot linter integration,
linked issue spec verification, coverage gate, and multi-perspective deep review.
"""

from concurrent.futures import ThreadPoolExecutor
import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

from .config import SmokeConfig
from .coverage_gate import CoverageGate, CoverageReport
from .diff_parser import DiffFile, parse_unified_diff
from .impact import ImpactAnalyzer, ImpactReport
from .indexer import SymbolIndex
from .issue_checker import IssueSpecChecker, IssueSpecResult
from .linters import LinterHub
from .llm import UnifiedLLM
from .lsp_client import LSPClient
from .sandbox import SandboxRunner
from .smokecode_config import LearningsStore, SmokeCodeRepoConfig
from .static_analyzer import StaticAnalyzer


SUMMARY_MARKER = "<!-- smoke-code-summary -->"

SEVERITY_BADGES = {
    "critical": "🔴 **CRITICAL**",
    "warning": "🟠 **WARNING**",
    "suggestion": "🟡 **SUGGESTION**",
    "nitpick": "🔵 **NITPICK**",
}


@dataclass
class ReviewFinding:
    file: str
    line: int
    severity: str  # "critical", "warning", "suggestion", "nitpick"
    category: str  # "bug", "security", "performance", "maintainability", "style"
    title: str
    body: str
    suggestion: Optional[str] = None
    confidence: float = 0.85
    source: str = "llm"
    proof_tier: str = "AI HEURISTIC"

    def to_github_comment_body(self) -> str:
        badge = SEVERITY_BADGES.get(self.severity, "🟡 **SUGGESTION**")
        conf_pct = int(round(self.confidence * 100))
        parts = [
            f"{badge} · `{self.proof_tier}` · `{self.category}` · *Confidence: {conf_pct}%*",
            f"**{self.title}**",
            "",
            self.body,
        ]
        if self.suggestion is not None and self.suggestion.strip():
            parts.extend([
                "",
                "```suggestion",
                self.suggestion.rstrip("\n"),
                "```",
            ])
        return "\n".join(parts)


@dataclass
class FileWalkthrough:
    file: str
    status: str
    summary: str
    risk: str = "low"


@dataclass
class ReviewReport:
    summary: str
    walkthrough: List[FileWalkthrough] = field(default_factory=list)
    sequence_diagram: str = ""
    findings: List[ReviewFinding] = field(default_factory=list)
    blast_radius: Optional[ImpactReport] = None
    issue_specs: List[IssueSpecResult] = field(default_factory=list)
    coverage: Optional[CoverageReport] = None
    poem: str = ""
    stats: Dict[str, Any] = field(default_factory=dict)

    def to_markdown(self) -> str:
        crit = sum(1 for f in self.findings if f.severity == "critical")
        warn = sum(1 for f in self.findings if f.severity == "warning")
        sugg = sum(1 for f in self.findings if f.severity == "suggestion")
        nit = sum(1 for f in self.findings if f.severity == "nitpick")

        lines = [
            SUMMARY_MARKER,
            "## 🥷💨 Smoke Code — AI PR Review",
            "",
            f"> **Files:** `{self.stats.get('files_reviewed', 0)}` | "
            f"**Diff:** `+{self.stats.get('additions', 0)} / -{self.stats.get('deletions', 0)}` | "
            f"🔴 `{crit}` Critical · 🟠 `{warn}` Warning · 🟡 `{sugg}` Suggestion · 🔵 `{nit}` Nitpick",
            "",
            "### Walkthrough",
            self.summary or "Reviewed the changes in this diff.",
            "",
        ]

        if self.walkthrough:
            lines.extend([
                "<details>",
                f"<summary>📂 File-by-File Changes ({len(self.walkthrough)} files)</summary>",
                "",
                "| File | Status | Risk | Summary |",
                "| :--- | :--- | :--- | :--- |",
            ])
            for fw in self.walkthrough:
                lines.append(f"| `{fw.file}` | `{fw.status}` | `{fw.risk}` | {fw.summary} |")
            lines.extend(["", "</details>", ""])

        if self.sequence_diagram and self.sequence_diagram.strip():
            diag = self.sequence_diagram.strip()
            if not diag.startswith("```"):
                diag = f"```mermaid\n{diag}\n```"
            lines.extend([
                "### Sequence & Flow Diagram",
                diag,
                "",
            ])

        if self.issue_specs:
            lines.extend([
                "### 🎯 Linked Issue Spec Verification",
                *[spec.to_markdown() for spec in self.issue_specs],
                "",
            ])

        if self.blast_radius is not None:
            lines.extend([
                "### 💥 Blast Radius & Cross-File Impact",
                self.blast_radius.to_markdown(),
                "",
            ])

        if self.coverage is not None and self.coverage.available:
            cov_md = self.coverage.to_markdown()
            if cov_md:
                lines.extend([
                    "### 📊 Test Coverage Gate",
                    cov_md,
                    "",
                ])

        if self.findings:
            lines.extend([
                f"### 🔍 Key Findings ({len(self.findings)})",
                "",
            ])
            for f in self.findings[:30]:
                badge = SEVERITY_BADGES.get(f.severity, "🟡 **SUGGESTION**")
                lines.append(f"- {badge} `{f.file}:{f.line}` — **{f.title}**: {f.body}")
            lines.append("")
        else:
            lines.extend([
                "### ✅ Key Findings",
                "No issues found! Clean diff.",
                "",
            ])

        if self.poem and self.poem.strip():
            lines.extend([
                "<details>",
                "<summary>🎭 Smoke Code Poem</summary>",
                "",
                self.poem.strip(),
                "",
                "</details>",
                "",
            ])

        lines.extend([
            "---",
            "*Commands: `/smoke review` · `/smoke fix` (auto-fix & verify tests) · `/smoke test` (generate unit tests) · `/smoke explain` · `/smoke learn <rule>`*",
        ])
        return "\n".join(lines)


class CodeReviewer:
    """Orchestrates static checks, linters, symbol-RAG, blast-radius, and map-reduce LLM review."""

    CHUNK_SIZE = 6

    def __init__(
        self,
        config: SmokeConfig,
        llm: Optional[UnifiedLLM] = None,
        repo_config: Optional[SmokeCodeRepoConfig] = None,
    ):
        self.config = config
        self.repo_dir = config.target_repo_dir.resolve()
        self.repo_config = repo_config or SmokeCodeRepoConfig.load(self.repo_dir)
        self.llm = llm or UnifiedLLM(
            provider=config.provider,
            model=config.model,
            api_key=config.api_key,
            base_url=config.base_url,
            timeout=config.timeout_per_run * 2,
        )
        self.static_analyzer = StaticAnalyzer()
        self.linter_hub = LinterHub(self.repo_dir)
        self.lsp_client = LSPClient(self.repo_dir)
        self.sandbox_runner = SandboxRunner(self.repo_dir, mode=config.sandbox_mode)
        self.impact_analyzer = ImpactAnalyzer(self.repo_dir)
        self.symbol_index = SymbolIndex(self.repo_dir)
        self.learnings = LearningsStore(self.repo_dir)

    def review_diff(
        self,
        diff_text: str,
        pr_title: str = "",
        pr_body: str = "",
        existing_comments: Optional[List[Dict[str, Any]]] = None,
        deep: Optional[bool] = None,
        linked_issues: Optional[List[Dict[str, Any]]] = None,
        coverage_threshold: float = 70.0,
        sandbox: Optional[bool] = None,
    ) -> ReviewReport:
        """Review a unified diff (with map-reduce chunking for large PRs) and return ReviewReport."""
        all_files = parse_unified_diff(diff_text)
        diff_files = [df for df in all_files if self.repo_config.should_review_file(df.path)]

        if not diff_files:
            return ReviewReport(
                summary="No reviewable files matched the configured path filters.",
                stats={"files_reviewed": 0, "additions": 0, "deletions": 0},
            )

        diff_map: Dict[str, DiffFile] = {df.path: df for df in diff_files}
        total_add = sum(df.additions for df in diff_files)
        total_del = sum(df.deletions for df in diff_files)

        # 1. Deterministic static analysis on changed lines
        static_findings: List[ReviewFinding] = []
        for df in diff_files:
            if df.status == "deleted" or df.is_binary:
                continue
            fp = self.repo_dir / df.path
            if fp.is_file():
                content = fp.read_text(encoding="utf-8", errors="ignore")
                sf_list = self.static_analyzer.analyze_file(
                    df.path, content, changed_lines=df.commentable_lines
                )
                for sf in sf_list:
                    static_findings.append(
                        ReviewFinding(
                            file=sf.file,
                            line=sf.line,
                            severity=sf.severity,
                            category=sf.category,
                            title=sf.title,
                            body=sf.body,
                            suggestion=sf.suggestion,
                            confidence=sf.confidence,
                            source="static",
                            proof_tier="COMPILER / LSP / SAST",
                        )
                    )

        # 2. Polyglot external linters / SAST + live LSP diagnostics
        linter_findings = self.linter_hub.run_on_diff(diff_files)
        for lf in linter_findings:
            lf.proof_tier = "COMPILER / LSP / SAST"
        lsp_findings = self.lsp_client.diagnose_diff(diff_files) if self.config.use_lsp else []
        linter_findings.extend(lsp_findings)

        # 3. Blast radius & Symbol-RAG context
        blast_report: Optional[ImpactReport] = None
        if self.repo_config.reviews.blast_radius:
            blast_report = self.impact_analyzer.analyze(diff_files)

        symbol_rag_ctx = self.symbol_index.resolve_diff_context(diff_files)
        custom_rules = self._gather_custom_instructions([df.path for df in diff_files])
        profile_note = (
            "Be thorough and flag bugs, edge cases, security risks, performance issues, and maintainability improvements."
            if self.repo_config.reviews.profile == "assertive"
            else "Focus only on high-impact bugs, security issues, and clear regressions. Skip minor style nitpicks."
        )

        # 4. Primary LLM review (single pass or map-reduce for large PRs)
        if len(diff_files) <= 8:
            numbered_diffs = "\n\n".join(df.format_numbered_diff(max_lines=220) for df in diff_files)
            primary_data = self._run_primary_llm_review(
                numbered_diffs=numbered_diffs,
                pr_title=pr_title,
                pr_body=pr_body,
                custom_rules=custom_rules,
                profile_note=profile_note,
                static_findings=static_findings + linter_findings,
                blast_report=blast_report,
                symbol_rag_ctx=symbol_rag_ctx,
            )
            llm_findings = self._parse_findings(primary_data.get("findings", []), source="llm")
        else:
            primary_data, llm_findings = self._run_map_reduce_review(
                diff_files=diff_files,
                pr_title=pr_title,
                pr_body=pr_body,
                custom_rules=custom_rules,
                profile_note=profile_note,
                static_findings=static_findings + linter_findings,
                blast_report=blast_report,
                symbol_rag_ctx=symbol_rag_ctx,
            )

        # 5. Deep multi-perspective passes (if requested) — non-fatal if a specialist pass times out
        use_deep = self.config.deep_review if deep is None else deep
        if use_deep:
            deep_diff = "\n\n".join(df.format_numbered_diff(max_lines=140) for df in diff_files[:12])
            for role, focus, source in [
                (
                    "Security & Concurrency Auditor",
                    "injection, auth/authz flaws, race conditions, resource leaks, unsafe deserialization, SSRF/XSS",
                    "deep-security",
                ),
                (
                    "Performance & Edge-Case Hunter",
                    "N+1 queries, O(n^2) loops, unbounded memory growth, null/empty inputs, off-by-one errors",
                    "deep-perf",
                ),
            ]:
                try:
                    llm_findings.extend(
                        self._run_specialist_pass(deep_diff, role=role, focus=focus, source=source)
                    )
                except Exception:
                    pass

        # 6. Merge, verify lines against diff, and deduplicate
        merged = self._verify_and_dedup(
            findings=static_findings + linter_findings + llm_findings,
            diff_map=diff_map,
            existing_comments=existing_comments or [],
        )

        # 6b. Adversarial sandbox proof for top critical/warning findings
        use_sb = self.config.use_sandbox if sandbox is None else sandbox
        if use_sb:
            for f in merged:
                if f.severity in ("critical", "warning") and f.proof_tier != "PROVEN IN SANDBOX":
                    proven, evidence = self.sandbox_runner.prove_finding(f, self.llm)
                    if proven:
                        f.proof_tier = "PROVEN IN SANDBOX"
                        f.confidence = 1.0
                        f.body = f"{f.body}\n\n**Sandbox Reproducer Traceback:**\n```\n{evidence}\n```"

        # 7. Linked Issue Spec Verification & Coverage Gate
        issue_specs: List[IssueSpecResult] = []
        if linked_issues:
            diff_overview = "\n".join(f"- {df.path} ({df.status}, +{df.additions}/-{df.deletions})" for df in diff_files)
            issue_specs = IssueSpecChecker(self.llm).check(linked_issues, diff_overview)

        coverage_report = CoverageGate(self.repo_dir, threshold=coverage_threshold).evaluate(
            [df.path for df in diff_files if df.status != "deleted"]
        )

        # Build walkthrough
        walkthrough_items: List[FileWalkthrough] = []
        raw_wt = primary_data.get("walkthrough") or []
        wt_by_file = {item.get("file"): item for item in raw_wt if isinstance(item, dict)}
        for df in diff_files:
            item = wt_by_file.get(df.path, {})
            walkthrough_items.append(
                FileWalkthrough(
                    file=df.path,
                    status=df.status,
                    summary=str(item.get("summary") or f"Modified (+{df.additions}/-{df.deletions})"),
                    risk=str(item.get("risk") or "low"),
                )
            )

        seq_diag = str(primary_data.get("sequence_diagram") or "") if self.repo_config.reviews.sequence_diagrams else ""
        poem = str(primary_data.get("poem") or "") if self.repo_config.reviews.poem else ""

        return ReviewReport(
            summary=str(primary_data.get("summary") or "Reviewed diff."),
            walkthrough=walkthrough_items,
            sequence_diagram=seq_diag,
            findings=merged,
            blast_radius=blast_report,
            issue_specs=issue_specs,
            coverage=coverage_report,
            poem=poem,
            stats={
                "files_reviewed": len(diff_files),
                "additions": total_add,
                "deletions": total_del,
            },
        )

    def _run_map_reduce_review(
        self,
        diff_files: List[DiffFile],
        pr_title: str,
        pr_body: str,
        custom_rules: str,
        profile_note: str,
        static_findings: List[ReviewFinding],
        blast_report: Optional[ImpactReport],
        symbol_rag_ctx: str,
    ) -> Tuple[Dict[str, Any], List[ReviewFinding]]:
        """Chunk large PRs (>8 files) and review chunks in parallel, then synthesize."""
        chunks = [diff_files[i:i + self.CHUNK_SIZE] for i in range(0, len(diff_files), self.CHUNK_SIZE)]

        def review_chunk(chunk: List[DiffFile]) -> Dict[str, Any]:
            numbered = "\n\n".join(df.format_numbered_diff(max_lines=180) for df in chunk)
            return self._run_primary_llm_review(
                numbered_diffs=numbered,
                pr_title=pr_title,
                pr_body=pr_body,
                custom_rules=custom_rules,
                profile_note=profile_note,
                static_findings=[f for f in static_findings if f.file in {c.path for c in chunk}],
                blast_report=blast_report,
                symbol_rag_ctx=symbol_rag_ctx,
            )

        with ThreadPoolExecutor(max_workers=min(4, len(chunks))) as pool:
            chunk_results = list(pool.map(review_chunk, chunks))

        all_walkthrough = []
        all_findings: List[ReviewFinding] = []
        summaries: List[str] = []
        diag = ""
        poem = ""
        for cr in chunk_results:
            if cr.get("summary"):
                summaries.append(str(cr["summary"]))
            if not diag and cr.get("sequence_diagram"):
                diag = str(cr["sequence_diagram"])
            if not poem and cr.get("poem"):
                poem = str(cr["poem"])
            all_walkthrough.extend(cr.get("walkthrough") or [])
            all_findings.extend(self._parse_findings(cr.get("findings", []), source="llm"))

        combined_summary = " ".join(summaries[:4]) if summaries else f"Reviewed {len(diff_files)} files across {len(chunks)} chunks."
        return {
            "summary": combined_summary,
            "walkthrough": all_walkthrough,
            "sequence_diagram": diag,
            "poem": poem,
        }, all_findings

    def _gather_custom_instructions(self, file_paths: List[str]) -> str:
        rules: List[str] = []
        for fp in file_paths:
            for inst in self.repo_config.instructions_for_file(fp):
                rules.append(f"[{fp}] {inst}")
        for learned in self.learnings.for_files(file_paths):
            rules.append(f"[learned] {learned}")
        return "\n".join(dict.fromkeys(rules))

    def _run_primary_llm_review(
        self,
        numbered_diffs: str,
        pr_title: str,
        pr_body: str,
        custom_rules: str,
        profile_note: str,
        static_findings: List[ReviewFinding],
        blast_report: Optional[ImpactReport],
        symbol_rag_ctx: str = "",
    ) -> Dict[str, Any]:
        static_ctx = "\n".join(
            f"- {f.file}:{f.line} [{f.severity}] {f.title}" for f in static_findings
        ) or "None"
        blast_ctx = blast_report.to_markdown() if blast_report else "Not computed"

        prompt = f"""
You are Smoke Code, an elite AI code reviewer.
Review the following unified diff with explicit `[L<line>]` line numbers.

PR Title: {pr_title or 'Local / Uncommitted Diff'}
PR Description: {pr_body or 'N/A'}
Review Profile: {self.repo_config.reviews.profile} — {profile_note}
Language: {self.repo_config.language}

Custom Path Instructions & Team Learnings:
{custom_rules or 'None'}

External Referenced Symbols in Repo (Symbol RAG):
{symbol_rag_ctx or 'None'}

Already-detected Static & Linter Findings (do not duplicate these):
{static_ctx}

Cross-File Blast Radius:
{blast_ctx}

Numbered Diff:
{numbered_diffs}

Respond with ONLY a valid JSON object matching this exact schema:
{{
  "summary": "2-4 sentence high-level PR walkthrough",
  "walkthrough": [
    {{"file": "path/to/file.py", "summary": "concise summary of change", "risk": "low|medium|high"}}
  ],
  "sequence_diagram": "mermaid sequenceDiagram or flowchart LR showing key control flow (or empty string if trivial)",
  "poem": "short 4-line rhyming poem about this change",
  "findings": [
    {{
      "file": "path/to/file.py",
      "line": 42,
      "severity": "critical|warning|suggestion|nitpick",
      "category": "bug|security|performance|maintainability|style",
      "title": "Short issue title",
      "body": "Clear explanation of why this matters and how to fix it.",
      "suggestion": "optional exact replacement line(s) for that line, or null",
      "confidence": 0.9
    }}
  ]
}}
"""
        raw = self.llm.generate(
            prompt,
            system_instruction="You are Smoke Code, a precise senior staff engineer code reviewer. Return ONLY valid JSON.",
        )
        return self._extract_json_dict(raw)

    def _run_specialist_pass(
        self,
        numbered_diffs: str,
        role: str,
        focus: str,
        source: str,
    ) -> List[ReviewFinding]:
        prompt = f"""
You are a {role}. Focus exclusively on: {focus}.
Inspect this numbered diff and report only high-confidence, actionable issues.

{numbered_diffs}

Return ONLY a JSON object:
{{"findings": [{{"file": "...", "line": 10, "severity": "critical|warning|suggestion", "category": "security|performance|bug", "title": "...", "body": "...", "suggestion": null, "confidence": 0.85}}]}}
"""
        raw = self.llm.generate(prompt, system_instruction=f"You are a {role}. Return ONLY valid JSON.")
        data = self._extract_json_dict(raw)
        return self._parse_findings(data.get("findings", []), source=source)

    @staticmethod
    def _extract_json_dict(raw: str) -> Dict[str, Any]:
        try:
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            if match:
                parsed = json.loads(match.group(0))
                if isinstance(parsed, dict):
                    return parsed
        except Exception:
            pass
        return {}

    @staticmethod
    def _parse_findings(raw_list: Any, source: str) -> List[ReviewFinding]:
        if not isinstance(raw_list, list):
            return []
        out: List[ReviewFinding] = []
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            file_path = str(item.get("file") or "").strip()
            if not file_path:
                continue
            try:
                line = int(item.get("line") or 1)
            except (TypeError, ValueError):
                line = 1
            sev = str(item.get("severity") or "suggestion").lower()
            if sev not in SEVERITY_BADGES:
                sev = "suggestion"
            try:
                conf = float(item.get("confidence", 0.85))
            except (TypeError, ValueError):
                conf = 0.85
            sugg = item.get("suggestion")
            out.append(
                ReviewFinding(
                    file=file_path,
                    line=line,
                    severity=sev,
                    category=str(item.get("category") or "maintainability").lower(),
                    title=str(item.get("title") or "Code review finding").strip(),
                    body=str(item.get("body") or "").strip(),
                    suggestion=str(sugg) if isinstance(sugg, str) and sugg.strip() else None,
                    confidence=max(0.0, min(1.0, conf)),
                    source=source,
                )
            )
        return out

    @staticmethod
    def _verify_and_dedup(
        findings: List[ReviewFinding],
        diff_map: Dict[str, DiffFile],
        existing_comments: List[Dict[str, Any]],
    ) -> List[ReviewFinding]:
        existing_keys: Set[Tuple[str, int]] = set()
        for c in existing_comments:
            p = c.get("path")
            ln = c.get("line") or c.get("original_line")
            if p and ln:
                existing_keys.add((str(p), int(ln)))

        seen: Set[Tuple[str, int, str]] = set()
        verified: List[ReviewFinding] = []

        sev_rank = {"critical": 0, "warning": 1, "suggestion": 2, "nitpick": 3}
        sorted_findings = sorted(findings, key=lambda f: (sev_rank.get(f.severity, 9), -f.confidence))

        for f in sorted_findings:
            df = diff_map.get(f.file)
            if df is None:
                continue
            snapped_line = df.nearest_commentable_line(f.line)
            if snapped_line is None:
                continue
            f.line = snapped_line

            if (f.file, f.line) in existing_keys:
                continue

            dedup_key = (f.file, f.line, f.title.lower()[:40])
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            verified.append(f)

        return verified
