"""
Smoke Code - AI Code Reviewer, Blast-Radius Analyzer & Autonomous Self-Healing Agent.
"""

__version__ = "2.1.0"
__author__ = "Shubhransh Gupta"

from .agent import SmokeCodeAgent
from .config import SmokeConfig, PatchConfig
from .reviewer import CodeReviewer, ReviewReport, ReviewFinding
from .smokecode_config import SmokeCodeRepoConfig

__all__ = [
    "SmokeCodeAgent",
    "SmokeConfig",
    "PatchConfig",
    "CodeReviewer",
    "ReviewReport",
    "ReviewFinding",
    "SmokeCodeRepoConfig",
    "__version__",
]
