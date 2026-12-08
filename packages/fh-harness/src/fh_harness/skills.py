"""Progressive-disclosure Markdown procedural skill library."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict


class SkillSummary(BaseModel):
    """Lightweight skill descriptor disclosed to the planner before full load."""

    model_config = ConfigDict(frozen=True)

    name: str
    description: str
    version: str = "1.0.0"


class SkillDocument(SkillSummary):
    """Full procedural skill loaded on demand."""

    body: str
    path: Path


def _parse_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    lines = raw.splitlines()
    if len(lines) < 3 or lines[0].strip() != "---":
        return {}, raw

    meta: dict[str, str] = {}
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
        if ":" in lines[idx]:
            key, value = lines[idx].split(":", 1)
            meta[key.strip()] = value.strip().strip('"').strip("'")

    if end_idx is None:
        return {}, raw
    body = "\n".join(lines[end_idx + 1 :]).strip()
    return meta, body


class SkillLibrary:
    """Manages versioned SKILL.md procedural recipes with progressive disclosure."""

    def __init__(self, skills_dir: Path) -> None:
        self._skills_dir = skills_dir
        self._skills_dir.mkdir(parents=True, exist_ok=True)

    def list_summaries(self) -> list[SkillSummary]:
        """Return only names and descriptions to avoid context bloat."""
        summaries: list[SkillSummary] = []
        for skill_file in sorted(self._skills_dir.glob("*/SKILL.md")):
            meta, _ = _parse_frontmatter(skill_file.read_text(encoding="utf-8"))
            name = meta.get("name", skill_file.parent.name)
            description = meta.get("description", "")
            version = meta.get("version", "1.0.0")
            summaries.append(SkillSummary(name=name, description=description, version=version))
        return summaries

    def load_skill(self, name: str) -> SkillDocument:
        """Load the full procedural body for a named skill."""
        for skill_file in self._skills_dir.glob("*/SKILL.md"):
            raw = skill_file.read_text(encoding="utf-8")
            meta, body = _parse_frontmatter(raw)
            skill_name = meta.get("name", skill_file.parent.name)
            if skill_name == name:
                return SkillDocument(
                    name=skill_name,
                    description=meta.get("description", ""),
                    version=meta.get("version", "1.0.0"),
                    body=body,
                    path=skill_file,
                )
        raise FileNotFoundError(f"Skill {name!r} not found in {self._skills_dir}")

    def upsert_skill(self, name: str, description: str, version: str, body: str) -> Path:
        """Write or update a skill markdown file cleanly."""
        target = self._skills_dir / name / "SKILL.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        content = (
            f"---\nname: {name}\ndescription: {description}\nversion: {version}\n---\n\n"
            f"{body.strip()}\n"
        )
        target.write_text(content, encoding="utf-8")
        return target
