"""依赖方向守卫（ADR-0001）：domain 只依赖标准库与自身。

用 AST 扫描而不是 grep，避免注释与字符串里的 import 造成误报/漏报。
"""

from __future__ import annotations

import ast
import pathlib

DOMAIN_DIR = pathlib.Path(__file__).resolve().parents[2] / "src" / "reliable_agent" / "domain"
FORBIDDEN_LAYERS = ("application", "infrastructure", "interfaces")


def _imported_modules(tree: ast.Module) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            modules.add(node.module)
    return modules


def test_domain_has_no_dependency_on_outer_layers() -> None:
    offenders: list[str] = []
    for path in sorted(DOMAIN_DIR.rglob("*.py")):
        modules = _imported_modules(ast.parse(path.read_text(encoding="utf-8")))
        for module in modules:
            if module.startswith("reliable_agent.") and not module.startswith(
                "reliable_agent.domain"
            ):
                offenders.append(f"{path.name} -> {module}")
            for layer in FORBIDDEN_LAYERS:
                if module == layer or module.startswith(f"{layer}."):
                    offenders.append(f"{path.name} -> {module}")
    assert not offenders, f"domain 层出现越界依赖: {offenders}"


def test_domain_does_not_read_global_time_or_env() -> None:
    """时间必须来自 domain/ids.py；domain 不读环境变量与文件系统。"""
    offenders: list[str] = []
    for path in sorted(DOMAIN_DIR.rglob("*.py")):
        if path.name == "ids.py":
            continue
        source = path.read_text(encoding="utf-8")
        for pattern in ("datetime.now(", "time.time(", "os.environ", "os.getenv"):
            if pattern in source:
                offenders.append(f"{path.name}: {pattern}")
    assert not offenders, f"domain 层出现越界访问: {offenders}"


def test_domain_module_count_is_intentional() -> None:
    """守护文件清单：新增模块需同时更新本测试，迫使评审注意分层变化。"""
    expected = {
        "__init__.py",
        "approval.py",
        "context.py",
        "context_engine.py",
        "digest.py",
        "errors.py",
        "events.py",
        "ids.py",
        "messages.py",
        "persistence.py",
        "policy.py",
        "protocols.py",
        "redaction.py",
        "skills.py",
        "risk.py",
        "state.py",
        "tools.py",
    }
    actual = {path.name for path in DOMAIN_DIR.glob("*.py")}
    assert actual == expected
