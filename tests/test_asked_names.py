"""A visit that asks for names of the whole repository is visited again when an answer changes, and not when there is one name more."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest

from py_ci_shared._core import clear_parse_cache
from py_ci_shared._core.lockstep import SharedPass
from py_ci_shared._core.perfile import FileCheck, run_check
from py_ci_shared._core.visit_state import AskedNames
from py_ci_shared.code_audit import scan_getattr_literal_on_known_dataclass, scan_getattr_unknown_attribute

logger = logging.getLogger(__name__)


@pytest.fixture(autouse=True)
def _own_cache(tmp_path_factory, monkeypatch):
    home = str(tmp_path_factory.mktemp("home"))
    monkeypatch.setenv("HOME", home)
    monkeypatch.setenv("USERPROFILE", home)
    monkeypatch.delenv("PY_CI_SHARED_NO_CACHE", raising=False)


def _in_a_pass(call: Any) -> Any:
    clear_parse_cache()
    checks = SharedPass()
    checks.add(int)
    return checks.add(call)()


def test_only_another_answer_makes_the_visits_start_anew(tmp_path, caplog):
    (tmp_path / "a.py").write_text("import alpha\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("import beta\n", encoding="utf-8")

    def run(*names: str) -> "tuple[dict[str, bool], int]":
        """What each file was told, and how many files were visited."""
        known, told = AskedNames("modules", names), {}
        caplog.clear()

        def visit(parsed: Any) -> None:
            logger.info("visit %s", parsed.rel)
            told[parsed.rel] = parsed.tree.body[0].names[0].name in known

        with caplog.at_level("INFO"):
            _in_a_pass(lambda: run_check(FileCheck(tmp_path, visit, lambda scan: None, use_git=False)))
        return told, sum(message.startswith("visit") for message in caplog.messages)

    assert run("alpha") == ({"a.py": True, "b.py": False}, 2)
    assert run("alpha") == ({"a.py": True, "b.py": False}, 0)
    assert run("alpha", "gamma") == ({"a.py": True, "b.py": False}, 0)  # nobody asked for the new name
    assert run("alpha", "beta") == ({"a.py": True, "b.py": True}, 2)  # an answer is another one now
    assert run("beta") == ({"a.py": False, "b.py": True}, 2)


_READ = """from dataclasses import dataclass
from {module} import Base


@dataclass
class Sheet(Base):
    size: int


def rows(sheet: Sheet):
    return getattr(sheet, "lines", None)
"""


@pytest.mark.parametrize("scan", [scan_getattr_unknown_attribute, scan_getattr_literal_on_known_dataclass])
def test_a_module_that_appears_later_changes_the_finding_as_without_the_cache(scan: Any, tmp_path: Path, monkeypatch):
    """While ``shapes`` is a package from outside, its class may have the attribute. Once it stands in the repository, the attribute is known to be missing."""
    (tmp_path / "sheet.py").write_text(_READ.format(module="shapes"), encoding="utf-8")
    (tmp_path / "other.py").write_text("x = 1\n", encoding="utf-8")

    def found() -> int:
        return len(_in_a_pass(lambda: scan(tmp_path)))

    assert [found(), found()] == [0, 0]
    (tmp_path / "unrelated.py").write_text("class Other:\n    pass\n", encoding="utf-8")
    assert found() == 0
    (tmp_path / "shapes.py").write_text("class Base:\n    pass\n", encoding="utf-8")
    assert [found(), found()] == [1, 1]
    (tmp_path / "shapes.py").unlink()
    assert found() == 0
    monkeypatch.setenv("PY_CI_SHARED_NO_CACHE", "1")
    assert found() == 0
