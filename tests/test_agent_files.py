from __future__ import annotations

from alibi import agent_files, engine


def test_new_installs_agent_instructions(tmp_path, db):
    root = tmp_path / "a"
    out = engine.new(root, db=str(db), source="sales", key="id", type_id="comparison")
    assert sorted(out["agent_files"]) == sorted(agent_files.FILES.values())
    claude = (root / "CLAUDE.md").read_text()
    assert "The analyst decides" in claude and "--user-words-file" in claude
    assert (root / ".claude/skills/alibi/SKILL.md").read_text().startswith("---\nname: alibi\n")
    assert (root / ".claude/commands/alibi-resume.md").exists()


def test_existing_instructions_are_kept(tmp_path, db):
    root = tmp_path / "b"
    root.mkdir()
    (root / "CLAUDE.md").write_text("my own rules")
    out = engine.new(root, db=str(db), source="sales", key="id", type_id="comparison")
    assert "CLAUDE.md" not in out["agent_files"]
    assert (root / "CLAUDE.md").read_text() == "my own rules"


def test_agent_files_can_be_skipped(tmp_path, db):
    root = tmp_path / "c"
    out = engine.new(root, db=str(db), source="sales", key="id", type_id="comparison", agent=False)
    assert out["agent_files"] == [] and not (root / "CLAUDE.md").exists()


def test_skill_lists_every_cli_command():
    from importlib import resources

    from alibi.cli import build_parser

    skill = resources.files("alibi").joinpath("agent/skill/SKILL.md").read_text()
    sub = next(a for a in build_parser()._actions if a.dest == "command")
    for name in sub.choices:
        if name != "new":
            assert f"alibi {name}" in skill, name
