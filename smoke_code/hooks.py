"""
Local Git Hooks installer/uninstaller for Smoke Code.
"""

import stat
from pathlib import Path
from typing import List, Optional


HOOK_MARKER = "# SMOKE_CODE_MANAGED_HOOK"

PRE_COMMIT_SCRIPT = f"""#!/usr/bin/env sh
{HOOK_MARKER}
echo "🥷💨 Smoke Code running pre-commit review on staged changes..."
smoke-code review --staged --fail-on-critical
"""

PRE_PUSH_SCRIPT = f"""#!/usr/bin/env sh
{HOOK_MARKER}
echo "🥷💨 Smoke Code running pre-push review..."
smoke-code review --base origin/main --fail-on-critical
"""


def install_git_hooks(repo_dir: Path, hooks: Optional[List[str]] = None) -> List[Path]:
    """Install Smoke Code pre-commit / pre-push git hooks."""
    git_hooks_dir = repo_dir / ".git" / "hooks"
    if not git_hooks_dir.is_dir():
        raise FileNotFoundError(f"Git hooks directory not found at {git_hooks_dir}")

    targets = hooks or ["pre-commit"]
    installed: List[Path] = []
    for name in targets:
        script = PRE_COMMIT_SCRIPT if name == "pre-commit" else PRE_PUSH_SCRIPT
        hook_path = git_hooks_dir / name
        hook_path.write_text(script, encoding="utf-8")
        mode = hook_path.stat().st_mode
        hook_path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        installed.append(hook_path)
    return installed


def uninstall_git_hooks(repo_dir: Path) -> List[str]:
    """Remove Smoke Code managed hooks from .git/hooks."""
    git_hooks_dir = repo_dir / ".git" / "hooks"
    removed: List[str] = []
    if not git_hooks_dir.is_dir():
        return removed
    for name in ("pre-commit", "pre-push"):
        hp = git_hooks_dir / name
        if hp.is_file() and HOOK_MARKER in hp.read_text(encoding="utf-8", errors="ignore"):
            hp.unlink()
            removed.append(name)
    return removed
