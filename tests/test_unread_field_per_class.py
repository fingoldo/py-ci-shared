"""One ``asdict`` call says something about the class it reads, not about every dataclass of the tree."""

from __future__ import annotations

from py_ci_shared.code_audit.unread_declared_field import scan_unread_declared_fields

SOURCE = """from dataclasses import asdict, dataclass, fields


@dataclass
class Dumped:
    a: int = 0


@dataclass
class Self:
    b: int = 0

    def names(self):
        return [f.name for f in fields(self)]


@dataclass
class Plain:
    unread: int = 0


@dataclass
class Result:
    for_the_caller: int = 0


def make():
    return Result(for_the_caller=1)


def dump(item: Dumped):
    return asdict(item)
"""


def test_a_generic_read_exempts_its_own_class_only(tmp_path):
    (tmp_path / "mod.py").write_text(SOURCE, encoding="utf-8")
    assert [(finding.line, finding.check) for finding in scan_unread_declared_fields(tmp_path)] == [(19, "unread_declared_field")]
