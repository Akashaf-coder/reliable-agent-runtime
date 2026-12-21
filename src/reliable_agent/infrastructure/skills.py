"""Skills 文件加载与上下文注入（M6，ADR-0010）。"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Collection
from pathlib import Path

from reliable_agent.domain.context_engine import ProjectInstructions, ProjectInstructionsLoader
from reliable_agent.domain.errors import SkillError
from reliable_agent.domain.skills import Skill
from reliable_agent.infrastructure.instructions import FileInstructionsLoader


class FileSkillLoader:
    def __init__(
        self,
        workspace_root: Path,
        *,
        skills_dir: str = ".skills",
        max_bytes: int = 64_000,
    ) -> None:
        if max_bytes <= 0:
            raise ValueError("max_bytes 必须大于 0")
        self._workspace = workspace_root.resolve()
        self._skills_dir = skills_dir
        self._max_bytes = max_bytes

    async def load(self) -> tuple[Skill, ...]:
        return await asyncio.to_thread(self._load_sync)

    def _load_sync(self) -> tuple[Skill, ...]:
        root = (self._workspace / self._skills_dir).resolve(strict=False)
        try:
            root.relative_to(self._workspace)
        except ValueError as exc:
            raise SkillError("skills 目录越出 workspace") from exc
        if not root.exists():
            return ()
        if root.is_symlink() or not root.is_dir():
            raise SkillError("skills 路径必须是普通目录（不能是符号链接）")
        skills: list[Skill] = []
        for child in sorted(root.iterdir()):
            if not child.is_dir():
                continue
            if child.is_symlink():
                raise SkillError(f"skill 目录不能是符号链接：{child.name}")
            skill_file = child / "SKILL.md"
            if skill_file.is_symlink():
                raise SkillError(f"SKILL.md 不能是符号链接：{child.name}")
            if not skill_file.is_file():
                raise SkillError(f"skill 目录缺少 SKILL.md：{child.name}")
            raw = skill_file.read_bytes()
            if len(raw) > self._max_bytes:
                raise SkillError(f"skill {child.name} 超过大小上限 {self._max_bytes}")
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise SkillError(f"skill {child.name} 不是 UTF-8 文本") from exc
            meta, body = _parse_skill(text, child.name)
            if meta["name"] != child.name:
                raise SkillError(f"skill name 与目录名不一致：{meta['name']} != {child.name}")
            source = skill_file.relative_to(self._workspace).as_posix()
            skills.append(
                Skill(
                    name=meta["name"],
                    description=meta["description"],
                    version=meta["version"],
                    content=body,
                    source=source,
                    sha256=hashlib.sha256(raw).hexdigest(),
                )
            )
        return tuple(skills)


def _parse_skill(text: str, dirname: str) -> tuple[dict[str, str], str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise SkillError(f"skill {dirname} 缺少 frontmatter")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration as exc:
        raise SkillError(f"skill {dirname} 的 frontmatter 没有结束 ---") from exc
    meta: dict[str, str] = {}
    for line in lines[1:end]:
        if not line.strip():
            continue
        if ":" not in line:
            raise SkillError(f"skill {dirname} frontmatter 行非法：{line!r}")
        key, value = line.split(":", 1)
        key = key.strip()
        if key not in {"name", "description", "version"}:
            raise SkillError(f"skill {dirname} frontmatter 有不支持的字段：{key}")
        if key in meta:
            raise SkillError(f"skill {dirname} frontmatter 重复字段：{key}")
        meta[key] = value.strip()
    if set(meta) != {"name", "description", "version"} or any(not value for value in meta.values()):
        raise SkillError(f"skill {dirname} 需要 name/description/version 三个非空字段")
    body = "\n".join(lines[end + 1 :]).strip()
    if not body:
        raise SkillError(f"skill {dirname} 正文为空")
    return meta, body


class SkillsInstructionsLoader:
    """把已信任 skills 追加到项目指令；未信任 skill 永不注入（ADR-0010）。"""

    def __init__(
        self,
        *,
        skill_loader: FileSkillLoader,
        base_loader: ProjectInstructionsLoader | None = None,
        trusted: Collection[str] = (),
        max_bytes: int = 64_000,
    ) -> None:
        self._skill_loader = skill_loader
        self._base_loader = base_loader
        self._trusted = frozenset(trusted)
        self._max_bytes = max_bytes

    async def load(self) -> ProjectInstructions | None:
        base = await self._base_loader.load() if self._base_loader is not None else None
        skills = await self._skill_loader.load()
        selected = [skill for skill in skills if skill.name in self._trusted]
        parts: list[str] = []
        refs: list[str] = []
        if base is not None:
            parts.append(base.content)
            refs.append(base.source)
        for skill in selected:
            parts.append(f"## Skill: {skill.reference}\n{skill.content}")
            refs.append(f"skill:{skill.reference}")
        if not parts:
            return None
        combined = "\n\n".join(parts)
        raw = combined.encode("utf-8")
        if len(raw) > self._max_bytes:
            raise SkillError("组合后的项目指令超过大小上限")
        return ProjectInstructions(
            source="+".join(refs),
            content=combined,
            sha256=hashlib.sha256(raw).hexdigest(),
            size_bytes=len(raw),
        )


__all__ = [
    "FileInstructionsLoader",
    "FileSkillLoader",
    "SkillsInstructionsLoader",
]
