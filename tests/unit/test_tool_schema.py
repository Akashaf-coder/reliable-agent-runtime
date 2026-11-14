"""工具 schema 的单一事实源与 M1 约束（ADR-0003 §2）。"""

from __future__ import annotations

import json

import pytest
from pydantic import BaseModel, ConfigDict

from reliable_agent.domain.errors import DomainValidationError
from reliable_agent.infrastructure.tools import ReadFileTool, SearchTextTool
from reliable_agent.infrastructure.tools.base import to_input_schema, truncate_utf8


@pytest.mark.parametrize("tool_class", [ReadFileTool, SearchTextTool])
def test_tool_schema_is_flat_and_closed(tool_class: type) -> None:
    schema = tool_class().input_schema
    rendered = json.dumps(schema, ensure_ascii=False)

    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert "$ref" not in rendered
    assert "$defs" not in rendered


def test_read_file_schema_marks_path_required() -> None:
    schema = ReadFileTool().input_schema
    assert schema["required"] == ["path"]
    assert schema["properties"]["start_line"]["anyOf"][0]["minimum"] == 1


def test_search_text_schema_documents_query_and_limit() -> None:
    schema = SearchTextTool().input_schema
    assert schema["required"] == ["query"]
    assert schema["properties"]["max_results"]["default"] == 50
    assert schema["properties"]["max_results"]["maximum"] == 500


def test_schema_rejects_model_without_extra_forbid() -> None:
    class _Open(BaseModel):
        value: str

    with pytest.raises(DomainValidationError, match="extra"):
        to_input_schema(_Open)


def test_schema_rejects_nested_models() -> None:
    class _Inner(BaseModel):
        model_config = ConfigDict(extra="forbid")
        x: int

    class _Outer(BaseModel):
        model_config = ConfigDict(extra="forbid")
        inner: _Inner

    with pytest.raises(DomainValidationError, match=r"\$defs|\$ref"):
        to_input_schema(_Outer)


@pytest.mark.parametrize(
    ("text", "limit", "expected_truncated"),
    [
        ("short", 100, False),
        ("x" * 50, 10, True),
        ("中文中文中文", 7, True),  # 每字 3 字节，7 字节只能放下 2 个字
    ],
)
def test_truncate_utf8_never_splits_characters(
    text: str, limit: int, expected_truncated: bool
) -> None:
    truncated_text, truncated = truncate_utf8(text, limit)

    assert truncated is expected_truncated
    assert len(truncated_text.encode("utf-8")) <= limit
    assert text.startswith(truncated_text)
