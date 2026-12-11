"""Agent instructions installed into every new analysis folder (Claude Code layout)."""

from __future__ import annotations

from importlib import resources
from pathlib import Path

# Source file in the package -> destination in the analysis folder.
FILES = {
    "agent/CLAUDE.md.in": "CLAUDE.md",
    "agent/skill/SKILL.md": ".claude/skills/alibi/SKILL.md",
    "agent/alibi-resume.md": ".claude/commands/alibi-resume.md",
}


def install(root: Path) -> list[str]:
    """Copy the instructions into `root`. Files that already exist are left untouched."""
    installed = []
    base = resources.files("alibi")
    for src, dest in FILES.items():
        target = root / dest
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(base.joinpath(src).read_text(encoding="utf-8"), encoding="utf-8")
        installed.append(dest)
    return installed
