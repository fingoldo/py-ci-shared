"""Scanner tests for unread_declared_field: a public dataclass field whose name is never read anywhere in the tree."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from py_ci_shared.code_audit import scan_unread_declared_fields

from ._helpers import _write


def test_declared_field_never_read_is_flagged(tmp_path: Path):
    _write(
        tmp_path,
        "spec.py",
        """
from dataclasses import dataclass

@dataclass
class CeilingTarget:
    tolerance: float = 0.005
    label: str = "x"
""",
    )
    _write(
        tmp_path,
        "use.py",
        """
def caveat(target):
    return target.label
""",
    )
    findings = scan_unread_declared_fields(tmp_path)
    assert [f.check for f in findings] == ["unread_declared_field"]
    assert "tolerance" in findings[0].detail
    assert findings[0].line == 5


def test_field_read_anywhere_in_the_tree_is_clean(tmp_path: Path):
    _write(
        tmp_path,
        "spec.py",
        """
from dataclasses import dataclass

@dataclass
class CeilingTarget:
    tolerance: float = 0.005
""",
    )
    _write(
        tmp_path,
        "gen.py",
        """
def caveat(target):
    return 0.01 if abs(x) > target.calibrate_to.tolerance else 0
""",
    )
    assert scan_unread_declared_fields(tmp_path) == []


def test_generic_reader_in_tree_suppresses_the_rule(tmp_path: Path):
    _write(
        tmp_path,
        "spec.py",
        """
from dataclasses import dataclass, asdict

@dataclass
class Spec:
    unused_knob: int = 1
""",
    )
    _write(
        tmp_path,
        "hash.py",
        """
from dataclasses import asdict

def content_hash(spec):
    return repr(asdict(spec))
""",
    )
    assert scan_unread_declared_fields(tmp_path) == []


def test_classvar_private_and_undecorated_classes_are_not_fields(tmp_path: Path):
    _write(
        tmp_path,
        "m.py",
        """
from dataclasses import dataclass
from typing import ClassVar

@dataclass
class A:
    LIMIT: ClassVar[int] = 3
    _private: int = 0

class Plain:
    never_read: int = 0
""",
    )
    assert scan_unread_declared_fields(tmp_path) == []


def test_audit_exempt_marker_with_reason_suppresses_one_field(tmp_path: Path):
    _write(
        tmp_path,
        "spec.py",
        """
from dataclasses import dataclass

@dataclass
class Spec:
    reserved: int = 0  # audit-exempt: unread_declared_field -- kept for the on-disk format of v1 results
""",
    )
    assert scan_unread_declared_fields(tmp_path) == []


_SPEC = "from dataclasses import dataclass\n@dataclass\nclass Target:\n    used: int = 0\n    dead: int = 0\n"


def _dead(tmp_path: Path, *files: str) -> "list[str]":
    for number, text in enumerate(files):
        _write(tmp_path, f"m{number}.py", text)
    return [f.detail.split("field `")[1].split("`")[0] for f in scan_unread_declared_fields(tmp_path)]


@pytest.mark.parametrize(
    ("header", "decorator"),
    [
        ("from dataclasses import dataclass as dcl", "dcl"),
        ("from dataclasses import dataclass as dcl", "dcl(frozen=True)"),
        ("import dataclasses as dc", "dc.dataclass"),
        ("from pydantic.dataclasses import dataclass", "dataclass"),
        ("from mylib import dataclass", "dataclass(slots=True)"),
        ("import pydantic", "pydantic.dataclasses.dataclass"),
    ],
)
def test_every_spelling_of_the_decorator_is_read(tmp_path: Path, header: str, decorator: str):
    assert _dead(tmp_path, f"{header}\n@{decorator}\nclass Target:\n    used: int = 0\n    dead: int = 0\n", "print(t.used)\n") == ["dead"]


@pytest.mark.parametrize(
    "words",
    [
        "# the caller reads t.dead here, and asdict(t) there\n",
        '"""Reads t.dead; see fields(t) and __dict__."""\n',
        'def f():\n    """Set by getattr(t, \'dead\')."""\n',
    ],
)
def test_a_comment_or_a_docstring_reads_no_field(tmp_path: Path, words: str):
    assert _dead(tmp_path, _SPEC, "print(t.used)\n", words) == ["dead"]


@pytest.mark.parametrize(
    "read",
    [
        "x = t.dead\n",
        "x = getattr(t, 'dead', 1)\n",
        "from operator import attrgetter\nkey = attrgetter('inner.dead')\n",
        "TEMPLATE = '{{ t.dead }}'\n",
        "TEXT = '{t.dead:>5}'\n",
        "text = f'{t.dead}'\n",
        "import dataclasses as dc\nrow = dc.asdict(t)\n",
        "from dataclasses import asdict as _plain\nrow = _plain(t)\n",
        "row = vars(t)\n",
        "row = t.__dict__\n",
        "from mylib import fields\nnames = fields(t)\n",
    ],
)
def test_code_and_strings_that_read_the_field_count(tmp_path: Path, read: str):
    assert _dead(tmp_path, _SPEC, "print(t.used)\n", read) == []


@pytest.mark.skipif(sys.version_info < (3, 10), reason="match statements need Python 3.10")
def test_a_class_pattern_reads_the_field(tmp_path: Path):
    assert _dead(tmp_path, _SPEC, "print(t.used)\n", "match t:\n    case Target(dead=n):\n        print(n)\n") == []


def test_a_method_called_fields_is_no_generic_read(tmp_path: Path):
    assert _dead(tmp_path, _SPEC, "print(t.used, schema.fields(), row.asdict())\n") == ["dead"]


def test_the_words_of_a_file_without_a_tree_count(tmp_path: Path):
    assert _dead(tmp_path, _SPEC, "print(t.used)\n", "def broken(:\n    t.dead\n") == []
