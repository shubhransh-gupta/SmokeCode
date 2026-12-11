"""
Repository-level configuration (.smokecode.yaml / .coderabbit.yaml) and persistent learnings store.
"""

import fnmatch
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml


DEFAULT_SMOKECODE_YAML = """# Smoke Code Configuration (.smokecode.yaml)
language: "en-US"

reviews:
  profile: "assertive" # "chill" or "assertive"
  high_level_summary: true
  sequence_diagrams: true
  poem: true
  blast_radius: true
  auto_test_gen: false
  auto_review:
    enabled: true
    ignore_title_keywords:
      - "WIP"
      - "DO NOT MERGE"
    base_branches:
      - "main"
      - "master"
  path_filters:
    - "!dist/**"
    - "!build/**"
    - "!*.lock"
    - "!package-lock.json"
    - "!*.min.js"
  path_instructions:
    - path: "src/**"
      instructions: "Check for edge cases, error handling, security issues, and clear docstrings."
    - path: "tests/**"
      instructions: "Ensure assertions are meaningful and edge cases are covered."
"""


@dataclass
class PathInstruction:
    path: str
    instructions: str


@dataclass
class AutoReviewConfig:
    enabled: bool = True
    ignore_title_keywords: List[str] = field(default_factory=lambda: ["WIP", "DO NOT MERGE"])
    base_branches: List[str] = field(default_factory=lambda: ["main", "master"])


@dataclass
class ReviewsConfig:
    profile: str = "assertive"
    high_level_summary: bool = True
    sequence_diagrams: bool = True
    poem: bool = True
    blast_radius: bool = True
    auto_test_gen: bool = False
    auto_review: AutoReviewConfig = field(default_factory=AutoReviewConfig)
    path_filters: List[str] = field(
        default_factory=lambda: ["!dist/**", "!build/**", "!*.lock", "!package-lock.json", "!*.min.js"]
    )
    path_instructions: List[PathInstruction] = field(default_factory=list)


@dataclass
class SmokeCodeRepoConfig:
    language: str = "en-US"
    reviews: ReviewsConfig = field(default_factory=ReviewsConfig)

    @classmethod
    def load(cls, repo_dir: Path) -> "SmokeCodeRepoConfig":
        """Load .smokecode.yaml, .smokecode.yml, or .coderabbit.yaml from repo_dir."""
        candidates = [
            repo_dir / ".smokecode.yaml",
            repo_dir / ".smokecode.yml",
            repo_dir / ".coderabbit.yaml",
        ]
        raw: Dict[str, Any] = {}
        for path in candidates:
            if path.is_file():
                try:
                    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        raw = loaded
                    break
                except Exception:
                    pass

        return cls.from_dict(raw)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SmokeCodeRepoConfig":
        rev_raw = data.get("reviews") or {}
        auto_raw = rev_raw.get("auto_review") or {}
        auto_cfg = AutoReviewConfig(
            enabled=bool(auto_raw.get("enabled", True)),
            ignore_title_keywords=list(auto_raw.get("ignore_title_keywords", ["WIP", "DO NOT MERGE"])),
            base_branches=list(auto_raw.get("base_branches", ["main", "master"])),
        )
        path_insts = [
            PathInstruction(path=str(item.get("path", "**")), instructions=str(item.get("instructions", "")))
            for item in (rev_raw.get("path_instructions") or [])
            if isinstance(item, dict) and item.get("instructions")
        ]
        default_filters = ["!dist/**", "!build/**", "!*.lock", "!package-lock.json", "!*.min.js"]
        reviews_cfg = ReviewsConfig(
            profile=str(rev_raw.get("profile", "assertive")).lower(),
            high_level_summary=bool(rev_raw.get("high_level_summary", True)),
            sequence_diagrams=bool(rev_raw.get("sequence_diagrams", True)),
            poem=bool(rev_raw.get("poem", True)),
            blast_radius=bool(rev_raw.get("blast_radius", True)),
            auto_test_gen=bool(rev_raw.get("auto_test_gen", False)),
            auto_review=auto_cfg,
            path_filters=list(rev_raw.get("path_filters", default_filters)),
            path_instructions=path_insts,
        )
        return cls(
            language=str(data.get("language", "en-US")),
            reviews=reviews_cfg,
        )

    def should_review_file(self, rel_path: str) -> bool:
        """Evaluate path_filters globs (supporting !exclusion patterns)."""
        includes = [p for p in self.reviews.path_filters if not p.startswith("!")]
        excludes = [p[1:] for p in self.reviews.path_filters if p.startswith("!")]

        if includes and not any(fnmatch.fnmatch(rel_path, pat) for pat in includes):
            return False
        if any(fnmatch.fnmatch(rel_path, pat) for pat in excludes):
            return False
        return True

    def instructions_for_file(self, rel_path: str) -> List[str]:
        """Return matching custom instructions for a file path."""
        matched = []
        for pi in self.reviews.path_instructions:
            if fnmatch.fnmatch(rel_path, pi.path):
                matched.append(pi.instructions)
        return matched


class LearningsStore:
    """Persistent repository learnings store (.smokecode/learnings.json)."""

    def __init__(self, repo_dir: Path):
        self.path = repo_dir / ".smokecode" / "learnings.json"

    def load(self) -> List[Dict[str, str]]:
        if not self.path.is_file():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def add(self, rule: str, scope: str = "**", source: str = "user") -> None:
        items = self.load()
        entry = {"rule": rule.strip(), "scope": scope, "source": source}
        if entry not in items:
            items.append(entry)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(items, indent=2), encoding="utf-8")

    def for_files(self, file_paths: List[str]) -> List[str]:
        items = self.load()
        matched = []
        for item in items:
            scope = item.get("scope", "**")
            if scope == "**" or any(fnmatch.fnmatch(fp, scope) for fp in file_paths):
                matched.append(item.get("rule", ""))
        return [m for m in matched if m]
