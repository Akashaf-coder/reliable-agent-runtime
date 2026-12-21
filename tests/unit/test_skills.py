"""M6：Skills 加载、版本/哈希、信任过滤与上下文注入。"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from reliable_agent.application.services import AgentService
from reliable_agent.config import Settings
from reliable_agent.domain.context_engine import ProjectInstructionsLoader
from reliable_agent.domain.errors import SkillError
from reliable_agent.infrastructure.instructions import FileInstructionsLoader
from reliable_agent.infrastructure.providers.fake import FakeProvider, text_step
from reliable_agent.infrastructure.skills import FileSkillLoader, SkillsInstructionsLoader


def _write_skill(
    root: Path,
    name: str,
    *,
    version: str = "1.0.0",
    body: str = "Follow the checklist.",
    description: str = "A useful skill",
) -> Path:
    skill_dir = root / ".skills" / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    path = skill_dir / "SKILL.md"
    path.write_text(
        f"---\nname: {name}\ndescription: {description}\nversion: {version}\n---\n{body}\n",
        encoding="utf-8",
    )
    return path


async def test_loader_reads_skills_with_version_and_digest(tmp_path: Path) -> None:
    path = _write_skill(tmp_path, "alpha", version="2.1.0")
    _write_skill(tmp_path, "beta")

    skills = await FileSkillLoader(tmp_path).load()

    assert [skill.name for skill in skills] == ["alpha", "beta"]
    alpha = skills[0]
    assert alpha.description == "A useful skill"
    assert alpha.version == "2.1.0"
    assert alpha.reference == "alpha@2.1.0"
    assert alpha.content == "Follow the checklist."
    assert alpha.source == ".skills/alpha/SKILL.md"
    assert alpha.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()


async def test_missing_skills_dir_returns_empty(tmp_path: Path) -> None:
    assert await FileSkillLoader(tmp_path).load() == ()


async def test_loader_rejects_invalid_frontmatter_and_identity(tmp_path: Path) -> None:
    bad = tmp_path / ".skills" / "bad"
    bad.mkdir(parents=True)
    (bad / "SKILL.md").write_text("no frontmatter", encoding="utf-8")
    with pytest.raises(SkillError, match="frontmatter"):
        await FileSkillLoader(tmp_path).load()

    (bad / "SKILL.md").write_text(
        "---\nname: other\ndescription: x\nversion: 1\n---\nbody\n", encoding="utf-8"
    )
    with pytest.raises(SkillError, match="不一致"):
        await FileSkillLoader(tmp_path).load()


async def test_loader_rejects_unknown_field_oversize_and_non_utf8(tmp_path: Path) -> None:
    path = _write_skill(tmp_path, "alpha")
    path.write_text(
        "---\nname: alpha\ndescription: x\nversion: 1\nextra: y\n---\nbody\n",
        encoding="utf-8",
    )
    with pytest.raises(SkillError, match="不支持"):
        await FileSkillLoader(tmp_path).load()

    _write_skill(tmp_path, "alpha", body="x" * 200)
    with pytest.raises(SkillError, match="大小上限"):
        await FileSkillLoader(tmp_path, max_bytes=100).load()

    path.write_bytes(b"\xff\xfe")
    with pytest.raises(SkillError, match="UTF-8"):
        await FileSkillLoader(tmp_path).load()


async def test_loader_rejects_symlink_and_escaping_skills_dir(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "SKILL.md").write_text(
        "---\nname: alpha\ndescription: x\nversion: 1\n---\nbody\n", encoding="utf-8"
    )
    link_dir = tmp_path / ".skills" / "alpha"
    link_dir.parent.mkdir(parents=True)
    link_dir.symlink_to(outside)
    with pytest.raises(SkillError, match="符号链接"):
        await FileSkillLoader(tmp_path).load()

    with pytest.raises(SkillError, match="越出"):
        await FileSkillLoader(tmp_path, skills_dir="../outside").load()


async def test_skills_instructions_filter_trusted_and_combine_agents(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("Project rules", encoding="utf-8")
    _write_skill(tmp_path, "alpha", body="Trusted body", version="1.2.3")
    _write_skill(tmp_path, "beta", body="Untrusted body")
    loader = SkillsInstructionsLoader(
        base_loader=FileInstructionsLoader(tmp_path),
        skill_loader=FileSkillLoader(tmp_path),
        trusted={"alpha"},
    )

    assert isinstance(loader, ProjectInstructionsLoader)
    loaded = await loader.load()

    assert loaded is not None
    assert "Project rules" in loaded.content
    assert "## Skill: alpha@1.2.3" in loaded.content
    assert "Trusted body" in loaded.content
    assert "Untrusted body" not in loaded.content
    assert loaded.source == "AGENTS.md+skill:alpha@1.2.3"
    assert loaded.sha256 == hashlib.sha256(loaded.content.encode()).hexdigest()


async def test_skills_instructions_dynamically_reload_and_empty_cases(tmp_path: Path) -> None:
    path = _write_skill(tmp_path, "alpha", body="v1 body", version="1.0.0")
    loader = SkillsInstructionsLoader(skill_loader=FileSkillLoader(tmp_path), trusted={"alpha"})
    first = await loader.load()
    assert first is not None
    assert "v1 body" in first.content
    path.write_text(
        "---\nname: alpha\ndescription: x\nversion: 2.0.0\n---\nv2 body\n", encoding="utf-8"
    )
    second = await loader.load()
    assert second is not None
    assert "v2 body" in second.content and "alpha@2.0.0" in second.content
    assert second.sha256 != first.sha256

    assert (
        await SkillsInstructionsLoader(skill_loader=FileSkillLoader(tmp_path), trusted=set()).load()
        is None
    )


def _settings(**skills: object) -> Settings:
    data = Settings.from_env(environ={}).model_dump()
    data["skills"].update({"enabled": True, "trusted": ["alpha"], **skills})
    return Settings.model_validate(data)


async def test_agent_service_injects_only_trusted_skill_text(tmp_path: Path) -> None:
    _write_skill(tmp_path, "alpha", body="Trusted alpha skill")
    _write_skill(tmp_path, "beta", body="Untrusted beta skill")
    provider = FakeProvider([text_step("ok")])
    service = AgentService(settings=_settings(), workspace=tmp_path, provider=provider)

    await service.ask("hello")

    messages = provider.requests[0].messages
    joined = "\n".join(message.content for message in messages)
    assert "Trusted alpha skill" in joined
    assert "Untrusted beta skill" not in joined
    assert any(
        message.metadata.get("kind") == "project_instructions" and "alpha@1.0.0" in message.content
        for message in messages
    )


async def test_skills_disabled_does_not_inject(tmp_path: Path) -> None:
    _write_skill(tmp_path, "alpha", body="Trusted alpha skill")
    provider = FakeProvider([text_step("ok")])
    service = AgentService(
        settings=Settings.from_env(environ={}), workspace=tmp_path, provider=provider
    )

    await service.ask("hello")

    assert "Trusted alpha skill" not in "\n".join(
        message.content for message in provider.requests[0].messages
    )


def test_skills_enabled_env_flag() -> None:
    assert Settings.from_env(environ={}).skills.enabled is False
    assert Settings.from_env(environ={"RAR_SKILLS_ENABLED": "true"}).skills.enabled is True
