"""Invariants over skills across dot_agents/, dot_claude/, and dot_gemini/.

- Every skill directory in dot_agents/skills/ has a matching symlink_<name> in
  dot_claude/skills/ pointing at ../../.agents/skills/<name> (Claude Code does not
  auto-discover ~/.agents/skills/).
- Every symlink_* in dot_claude/skills/ targets an existing skill in dot_agents/skills/
  (no dangling repo symlinks; host-only symlinks outside the repo are untouched).
- Every skill directory across all three roots has a SKILL.md (or SKILL.md.tmpl) whose
  YAML frontmatter declares ``name`` equal to the directory name and a non-empty
  ``description``.
- A skill kept as one copy per harness (same name under dot_claude/ and dot_gemini/)
  has the same ``description`` in both.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
AGENTS_SKILLS = REPO_ROOT / "dot_agents" / "skills"
CLAUDE_SKILLS = REPO_ROOT / "dot_claude" / "skills"
GEMINI_SKILLS = REPO_ROOT / "dot_gemini" / "config" / "skills"


def skill_dirs(root: Path) -> list[Path]:
    if not root.exists():
        return []
    return sorted(p for p in root.iterdir() if p.is_dir())


def parse_frontmatter(path: Path) -> dict[str, object]:
    text = path.read_text()
    match = re.match(r"\A---\n(.*?)\n---\n", text, re.DOTALL)
    assert match, f"{path.relative_to(REPO_ROOT)}: missing YAML frontmatter"
    fields = yaml.safe_load(match.group(1))
    assert isinstance(fields, dict), f"{path.relative_to(REPO_ROOT)}: frontmatter is not a mapping"
    return fields


def test_every_shared_skill_is_symlinked_into_claude():
    shared = {p.name for p in skill_dirs(AGENTS_SKILLS)}
    assert shared, f"no shared skills under {AGENTS_SKILLS}"

    missing = []
    wrong_target = []
    for name in sorted(shared):
        link = CLAUDE_SKILLS / f"symlink_{name}"
        if not link.is_file():
            missing.append(name)
            continue
        expected = f"../../.agents/skills/{name}"
        actual = link.read_text().strip()
        if actual != expected:
            wrong_target.append((name, actual, expected))
        assert not (CLAUDE_SKILLS / name).exists(), (
            f"dot_claude/skills/{name}: exists alongside symlink_{name}"
        )

    assert not missing, f"shared skills missing dot_claude/skills/symlink_*: {missing}"
    assert not wrong_target, f"wrong symlink target(s): {wrong_target}"


def test_no_dangling_claude_skill_symlinks():
    shared = {p.name for p in skill_dirs(AGENTS_SKILLS)}
    dangling = []
    for link in sorted(CLAUDE_SKILLS.glob("symlink_*")):
        name = link.name.removeprefix("symlink_")
        if name not in shared:
            dangling.append((link.name, link.read_text().strip()))
    assert not dangling, (
        f"dot_claude/skills/symlink_* without matching dot_agents/skills: {dangling}"
    )


def test_every_skill_has_valid_frontmatter():
    for root in (AGENTS_SKILLS, CLAUDE_SKILLS, GEMINI_SKILLS):
        for directory in skill_dirs(root):
            if root == CLAUDE_SKILLS and (directory / "dot_claude-plugin").is_dir():
                continue
            candidates = [directory / "SKILL.md", directory / "SKILL.md.tmpl"]
            files = [p for p in candidates if p.is_file()]
            assert len(files) == 1, (
                f"{directory.relative_to(REPO_ROOT)}: expected exactly one SKILL.md[.tmpl]"
            )
            fields = parse_frontmatter(files[0])
            assert fields.get("name") == directory.name, (
                f"{files[0].relative_to(REPO_ROOT)}: frontmatter name must equal {directory.name!r}"
            )
            desc = fields.get("description")
            assert isinstance(desc, str) and desc.strip(), (
                f"{files[0].relative_to(REPO_ROOT)}: frontmatter description must be non-empty"
            )


def skill_file(directory: Path) -> Path | None:
    for name in ("SKILL.md", "SKILL.md.tmpl"):
        if (directory / name).is_file():
            return directory / name
    return None


def test_per_harness_copies_share_a_description():
    claude = {p.name: skill_file(p) for p in skill_dirs(CLAUDE_SKILLS)}
    gemini = {p.name: skill_file(p) for p in skill_dirs(GEMINI_SKILLS)}
    both = sorted(n for n in claude.keys() & gemini.keys() if claude[n] and gemini[n])
    assert both, "no skill has a copy in both dot_claude/ and dot_gemini/"

    drifted = [
        name
        for name in both
        if parse_frontmatter(claude[name])["description"]
        != parse_frontmatter(gemini[name])["description"]
    ]
    assert not drifted, f"description differs between harness copies: {drifted}"
