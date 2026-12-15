"""项目指令加载（ADR-0007 §3，M3-T3）。"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from reliable_agent.domain.context_engine import ProjectInstructions, ProjectInstructionsLoader
from reliable_agent.domain.errors import DomainValidationError, ProjectInstructionsError
from reliable_agent.infrastructure.instructions import FileInstructionsLoader


def test_loader_satisfies_protocol(tmp_path: Path) -> None:
    assert isinstance(FileInstructionsLoader(tmp_path), ProjectInstructionsLoader)


async def test_missing_agents_md_returns_none(tmp_path: Path) -> None:
    assert await FileInstructionsLoader(tmp_path).load() is None


async def test_nested_agents_md_is_not_loaded(tmp_path: Path) -> None:
    """M3 只加载 workspace 根；嵌套 AGENTS.md 不在范围（ADR-0007 §3）。"""
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "AGENTS.md").write_text("nested", encoding="utf-8")

    assert await FileInstructionsLoader(tmp_path).load() is None


async def test_loads_content_with_source_and_digest(tmp_path: Path) -> None:
    raw = "# 项目规则\n先读规范。\n".encode()
    (tmp_path / "AGENTS.md").write_bytes(raw)

    loaded = await FileInstructionsLoader(tmp_path).load()

    assert isinstance(loaded, ProjectInstructions)
    assert loaded.source == "AGENTS.md"
    assert loaded.content == raw.decode()
    assert loaded.sha256 == hashlib.sha256(raw).hexdigest()
    assert loaded.size_bytes == len(raw)


async def test_manifest_records_source_digest_and_size(tmp_path: Path) -> None:
    raw = b"rules"
    (tmp_path / "AGENTS.md").write_bytes(raw)

    loaded = await FileInstructionsLoader(tmp_path).load()
    assert loaded is not None

    assert loaded.to_manifest() == {
        "source": "AGENTS.md",
        "sha256": hashlib.sha256(raw).hexdigest(),
        "size_bytes": len(raw),
    }


async def test_size_limit_is_enforced_explicitly(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("x" * 100, encoding="utf-8")

    with pytest.raises(ProjectInstructionsError, match="大小上限"):
        await FileInstructionsLoader(tmp_path, max_bytes=50).load()


async def test_non_utf8_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_bytes(b"\xff\xfe\x00")

    with pytest.raises(ProjectInstructionsError, match="UTF-8"):
        await FileInstructionsLoader(tmp_path).load()


async def test_directory_named_agents_md_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").mkdir()

    with pytest.raises(ProjectInstructionsError, match="不是普通文件"):
        await FileInstructionsLoader(tmp_path).load()


async def test_symlink_outside_workspace_is_rejected(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside-agents.md"
    outside.write_text("secret instructions", encoding="utf-8")
    workspace = tmp_path / "work"
    workspace.mkdir()
    (workspace / "AGENTS.md").symlink_to(outside)

    try:
        with pytest.raises(ProjectInstructionsError, match="工作区之外"):
            await FileInstructionsLoader(workspace).load()
    finally:
        outside.unlink()


async def test_symlink_inside_workspace_is_allowed(tmp_path: Path) -> None:
    (tmp_path / "real.md").write_text("rules", encoding="utf-8")
    (tmp_path / "AGENTS.md").symlink_to(tmp_path / "real.md")

    loaded = await FileInstructionsLoader(tmp_path).load()

    assert loaded is not None
    assert loaded.source == "AGENTS.md"
    assert loaded.content == "rules"


def test_loader_rejects_bad_max_bytes(tmp_path: Path) -> None:
    with pytest.raises(DomainValidationError):
        FileInstructionsLoader(tmp_path, max_bytes=0)
    with pytest.raises(DomainValidationError):
        FileInstructionsLoader(tmp_path, max_bytes=True)


def test_project_instructions_validation() -> None:
    with pytest.raises(DomainValidationError):
        ProjectInstructions(source="", content="x", sha256="0" * 64, size_bytes=0)
    with pytest.raises(DomainValidationError):
        ProjectInstructions(source="AGENTS.md", content="x", sha256="bad", size_bytes=1)
    with pytest.raises(DomainValidationError):
        ProjectInstructions(source="AGENTS.md", content="x", sha256="0" * 64, size_bytes=True)
