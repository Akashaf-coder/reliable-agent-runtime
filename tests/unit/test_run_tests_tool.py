"""M5：run_tests 通过受限命令机制运行测试并返回失败证据。"""

from __future__ import annotations

import sys
from pathlib import Path

from reliable_agent.domain.errors import ErrorCode
from reliable_agent.domain.tools import ToolResultStatus
from reliable_agent.infrastructure.tools.tests import RunTestsTool
from tests.factories import make_tool_context


async def test_run_tests_reports_passing_and_failing_output(tmp_path: Path) -> None:
    (tmp_path / "test_sample.py").write_text(
        "def test_ok():\n    assert 1 + 1 == 2\n", encoding="utf-8"
    )
    tool = RunTestsTool(command=(sys.executable, "-m", "pytest", "-q"))
    ctx = make_tool_context(tmp_path)

    passed = await tool.execute({"targets": ["test_sample.py"]}, ctx)
    assert passed.status is ToolResultStatus.SUCCESS
    assert isinstance(passed.output, dict)
    assert passed.output["exit_code"] == 0
    assert "passed" in passed.output["output"]

    (tmp_path / "test_sample.py").write_text(
        "def test_bad():\n    assert 1 + 1 == 3\n", encoding="utf-8"
    )
    failed = await tool.execute({"targets": ["test_sample.py"]}, ctx)
    assert failed.status is ToolResultStatus.ERROR
    assert failed.error is not None
    assert failed.error.code is ErrorCode.EXECUTION_FAILED
    assert failed.error.details["exit_code"] == 1
    assert "test_bad" in str(failed.error.details["output"])


async def test_run_tests_rejects_out_of_scope_targets(tmp_path: Path) -> None:
    tool = RunTestsTool(command=(sys.executable, "-m", "pytest", "-q"))
    ctx = make_tool_context(tmp_path)
    for target in ("../outside.py", "/etc/passwd"):
        result = await tool.execute({"targets": [target]}, ctx)
        assert result.status is ToolResultStatus.ERROR
        assert result.error is not None and result.error.code is ErrorCode.PATH_OUT_OF_SCOPE
