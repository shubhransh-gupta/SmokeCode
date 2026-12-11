"""
SARIF 2.1.0 Exporter for Smoke Code.
Allows Smoke Code findings to be ingested natively by GitHub Code Scanning,
GitLab Security Dashboard, VS Code SARIF Viewer, and any CI/CD system.
"""

import json
from typing import Any, Dict, List

from . import __version__
from .reviewer import ReviewReport


SARIF_LEVEL_MAP = {
    "critical": "error",
    "warning": "warning",
    "suggestion": "note",
    "nitpick": "note",
}


def report_to_sarif(report: ReviewReport) -> Dict[str, Any]:
    """Convert a ReviewReport into a valid SARIF 2.1.0 dictionary."""
    rules: Dict[str, Dict[str, Any]] = {}
    results: List[Dict[str, Any]] = []

    for f in report.findings:
        rule_id = f"smoke-code/{f.category}/{f.title.lower().replace(' ', '-')[:40]}"
        if rule_id not in rules:
            rules[rule_id] = {
                "id": rule_id,
                "name": f.title,
                "shortDescription": {"text": f.title},
                "defaultConfiguration": {"level": SARIF_LEVEL_MAP.get(f.severity, "note")},
                "properties": {"category": f.category, "source": f.source},
            }
        results.append({
            "ruleId": rule_id,
            "level": SARIF_LEVEL_MAP.get(f.severity, "note"),
            "message": {"text": f"[{f.proof_tier}] {f.title}: {f.body}"},
            "locations": [
                {
                    "physicalLocation": {
                        "artifactLocation": {"uri": f.file},
                        "region": {"startLine": max(1, int(f.line))},
                    }
                }
            ],
            "properties": {
                "confidence": f.confidence,
                "proof_tier": f.proof_tier,
                "source": f.source,
            },
        })

    return {
        "$schema": "https://raw.githubusercontent.com/oasis-tcs/sarif-spec/master/Schemata/sarif-schema-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "Smoke Code",
                        "version": __version__,
                        "informationUri": "https://github.com/shubhransh-gupta/SmokeCode",
                        "rules": list(rules.values()),
                    }
                },
                "results": results,
            }
        ],
    }


def report_to_sarif_json(report: ReviewReport, indent: int = 2) -> str:
    return json.dumps(report_to_sarif(report), indent=indent)
