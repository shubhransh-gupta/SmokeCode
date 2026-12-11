"""
Forge registry and CI auto-detection for Smoke Code.
"""

import os
from typing import Optional

from .base import ForgeProvider, PRMetadata
from .bitbucket import BitbucketForge
from .github import GitHubForge
from .gitlab import GitLabForge


def create_forge(forge_name: Optional[str] = None, token: Optional[str] = None) -> ForgeProvider:
    """Create a ForgeProvider explicitly or auto-detect from CI environment."""
    name = (forge_name or "").lower().strip()
    if not name:
        if os.getenv("GITLAB_CI") or os.getenv("CI_MERGE_REQUEST_IID"):
            name = "gitlab"
        elif os.getenv("BITBUCKET_BUILD_NUMBER") or os.getenv("BITBUCKET_PR_ID"):
            name = "bitbucket"
        else:
            name = "github"

    if name == "gitlab":
        return GitLabForge(token=token)
    if name == "bitbucket":
        return BitbucketForge(token=token)
    return GitHubForge(token=token)


__all__ = [
    "ForgeProvider",
    "PRMetadata",
    "GitHubForge",
    "GitLabForge",
    "BitbucketForge",
    "create_forge",
]
