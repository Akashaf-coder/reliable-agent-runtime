"""Skills 领域类型（M6，ADR-0010）。技能是只读 markdown 指令包，不含可执行代码。"""

from __future__ import annotations

import re
from dataclasses import dataclass

from reliable_agent.domain.errors import DomainValidationError

_SKILL_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


@dataclass(frozen=True, slots=True)
class Skill:
    name: str
    description: str
    version: str
    content: str
    source: str
    sha256: str

    def __post_init__(self) -> None:
        if not _SKILL_NAME.fullmatch(self.name):
            raise DomainValidationError(f"非法 skill 名称: {self.name!r}")
        for field_name in ("description", "version", "source"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise DomainValidationError(f"skill.{field_name} 不能为空")
        if not isinstance(self.content, str) or not self.content.strip():
            raise DomainValidationError("skill.content 不能为空")
        if not re.fullmatch(r"[0-9a-f]{64}", self.sha256):
            raise DomainValidationError("skill.sha256 必须是 64 位小写十六进制")

    @property
    def reference(self) -> str:
        return f"{self.name}@{self.version}"
