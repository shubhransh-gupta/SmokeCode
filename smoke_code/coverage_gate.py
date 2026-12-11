"""
Test Coverage Gate for Smoke Code.
Inspects coverage.xml (or Jest coverage-summary.json) for changed files
and reports whether changed code meets the coverage threshold.
"""

import json
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List


@dataclass
class CoverageReport:
    available: bool = False
    threshold: float = 70.0
    file_coverage: Dict[str, float] = field(default_factory=dict)
    below_threshold: List[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.below_threshold

    def to_markdown(self) -> str:
        if not self.available or not self.file_coverage:
            return ""
        status = "✅ PASSED" if self.passed else "⚠️ BELOW THRESHOLD"
        lines = [f"**Coverage Gate (`{self.threshold:.0f}%` min):** `{status}`"]
        for fp, pct in sorted(self.file_coverage.items()):
            mark = "✅" if pct >= self.threshold else "⚠️"
            lines.append(f"- {mark} `{fp}`: `{pct:.1f}%`")
        return "\n".join(lines)


class CoverageGate:
    """Checks coverage artifacts (Cobertura XML or Jest JSON) for changed files."""

    def __init__(self, repo_dir: Path, threshold: float = 70.0):
        self.repo_dir = repo_dir
        self.threshold = threshold

    def evaluate(self, changed_files: List[str]) -> CoverageReport:
        xml_path = self.repo_dir / "coverage.xml"
        jest_path = self.repo_dir / "coverage" / "coverage-summary.json"

        cov_map: Dict[str, float] = {}
        if xml_path.is_file():
            cov_map = self._parse_cobertura_xml(xml_path)
        elif jest_path.is_file():
            cov_map = self._parse_jest_json(jest_path)

        if not cov_map:
            return CoverageReport(available=False, threshold=self.threshold)

        matched: Dict[str, float] = {}
        below: List[str] = []
        for cf in changed_files:
            for k, pct in cov_map.items():
                if cf == k or k.endswith(cf) or cf.endswith(k):
                    matched[cf] = pct
                    if pct < self.threshold:
                        below.append(cf)
                    break

        return CoverageReport(
            available=bool(matched),
            threshold=self.threshold,
            file_coverage=matched,
            below_threshold=below,
        )

    @staticmethod
    def _parse_cobertura_xml(xml_path: Path) -> Dict[str, float]:
        out: Dict[str, float] = {}
        try:
            tree = ET.parse(xml_path)
            for cls_el in tree.findall(".//class"):
                filename = cls_el.attrib.get("filename")
                rate = cls_el.attrib.get("line-rate")
                if filename and rate is not None:
                    out[filename] = float(rate) * 100.0
        except Exception:
            pass
        return out

    @staticmethod
    def _parse_jest_json(json_path: Path) -> Dict[str, float]:
        out: Dict[str, float] = {}
        try:
            data = json.loads(json_path.read_text(encoding="utf-8"))
            for k, v in data.items():
                if k == "total" or not isinstance(v, dict):
                    continue
                lines_info = v.get("lines") or {}
                pct = lines_info.get("pct")
                if pct is not None:
                    out[k] = float(pct)
        except Exception:
            pass
        return out
