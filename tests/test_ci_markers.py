"""_ci_markers: Python versions, requirement markers and the standard library of an environment that is only partly known."""

from __future__ import annotations

import sys
from typing import Optional

import pytest

from py_ci_shared._ci_markers import and_markers, compare_versions, eval_marker, ever_stdlib, in_stdlib, is_stdlib, python_version

_VERSIONS = [(3, 8), (3, 9), (3, 10), (3, 11), (3, 12), (3, 13), (3, 14)]


@pytest.mark.parametrize(
    ("text", "version"),
    [
        ("3.11", (3, 11)),
        (3.12, (3, 12)),
        ("3.11.4", (3, 11)),
        ("cpython-3.12", (3, 12)),
        ("python3.10", (3, 10)),
        ("py3.9", (3, 9)),
        ("CPython@3.13", (3, 13)),
        ("3.x", None),
        ("3", None),
        (">=3.9", None),
        ("", None),
        (None, None),
    ],
)
def test_the_python_that_an_input_names(text: object, version: "Optional[tuple[int, int]]") -> None:
    assert python_version(text) == version


@pytest.mark.parametrize(
    ("marker", "python", "system", "holds"),
    [
        ("python_version >= '3.10'", (3, 11), None, True),
        ("python_version < '3.10'", (3, 11), None, False),
        ("python_version < '3.10'", None, "linux", None),
        ("'3.10' <= python_version", (3, 9), None, False),
        ("python_version == '3.11.*'", (3, 11), None, True),
        ("python_full_version >= '3.11.4'", (3, 11), None, None),
        ("python_full_version >= '3.11.4'", (3, 12), None, True),
        ("python_version ~= '3.9'", (3, 11), None, True),
        ("python_version in '3.9 3.10'", (3, 10), None, True),
        ("sys_platform == 'win32'", (3, 11), "win32", True),
        ("sys_platform == 'win32'", (3, 11), "linux", False),
        ("sys_platform == 'win32'", (3, 11), None, None),
        ("platform_system != 'Windows'", None, "darwin", True),
        ("os_name == 'nt'", None, "win32", True),
        ("sys_platform in 'linux darwin'", None, "linux", True),
        ("sys_platform not in 'linux darwin'", None, "win32", True),
        ("platform_machine == 'arm64'", (3, 11), "darwin", None),
        ("platform_machine == 'arm64' and sys_platform == 'win32'", (3, 11), "darwin", False),
        ("platform_machine == 'arm64' or sys_platform == 'darwin'", (3, 11), "darwin", True),
        ("(python_version < '3.10' or os_name == 'nt') and sys_platform == 'win32'", (3, 11), "win32", True),
        ("python_version < '3.10' or os_name == 'nt' and sys_platform == 'win32'", (3, 9), "linux", True),
        ("extra == 'dev'", (3, 11), "linux", None),
        ("python_version >=", (3, 11), "linux", None),
        ("", (3, 11), "linux", None),
    ],
)
def test_a_marker_in_a_partly_known_environment(marker: str, python: "Optional[tuple[int, int]]", system: Optional[str], holds: Optional[bool]) -> None:
    assert eval_marker(marker, python, system) is holds


def test_the_markers_agree_with_packaging() -> None:
    markers = pytest.importorskip("packaging.markers")
    systems = {"linux": ("Linux", "posix"), "win32": ("Windows", "nt"), "darwin": ("Darwin", "posix")}
    texts = [f"python_version {op} '{version}'" for op in ("<", "<=", ">", ">=", "==", "!=", "~=") for version in ("3.8", "3.10", "3.12")]
    texts += [f"sys_platform {op} '{system}'" for op in ("==", "!=", "in", "not in") for system in systems]
    texts += [f"{a} {join} {b}" for a in texts[::5] for join in ("and", "or") for b in texts[::7]]
    for text in texts:
        for python in _VERSIONS:
            for system, (name, os_name) in systems.items():
                known = {"python_version": f"{python[0]}.{python[1]}", "sys_platform": system, "platform_system": name, "os_name": os_name}
                assert eval_marker(text, python, system) == markers.Marker(text).evaluate(known), (text, python, system)


def test_two_markers_together() -> None:
    assert and_markers("a == 'b' or c == 'd'", "e == 'f'") == "(a == 'b' or c == 'd') and (e == 'f')"
    assert and_markers(None, "x") == and_markers("x", "") == "x" and and_markers(None, None) is None


def test_versions_of_different_length_are_compared_as_far_as_they_go() -> None:
    assert compare_versions((3, 11), "==", (3,)) and compare_versions((3, 11), ">", (3,)) and not compare_versions((3,), "<", (3, 0))
    assert compare_versions((3, 11), "=>", (3,)) is None


# --------------------------------------------------------------------------------------------------------------------
# the standard library


@pytest.mark.parametrize(
    ("name", "python", "system", "there"),
    [
        ("json", None, None, True),
        ("tomllib", (3, 10), "linux", False),
        ("tomllib", (3, 11), "linux", True),
        ("tomllib", None, "linux", None),
        ("distutils", (3, 11), "linux", True),
        ("distutils", (3, 12), "linux", False),
        ("winreg", (3, 11), "linux", False),
        ("winreg", (3, 11), "win32", True),
        ("winreg", (3, 11), None, None),
        ("fcntl", (3, 11), "win32", False),
        ("crypt", (3, 12), "win32", False),
        ("crypt", (3, 12), "linux", True),
        ("crypt", (3, 13), "linux", False),
        ("zoneinfo", (3, 8), None, False),
    ],
)
def test_a_module_of_the_standard_library_by_version_and_system(
    name: str, python: "Optional[tuple[int, int]]", system: Optional[str], there: Optional[bool]
) -> None:
    assert ever_stdlib(name) and in_stdlib(name, python, system) is there


@pytest.mark.skipif(sys.version_info < (3, 10), reason="sys.stdlib_module_names is new in Python 3.10")
def test_the_tables_agree_with_the_interpreter_that_runs_the_tests() -> None:
    names = sys.stdlib_module_names
    here = sys.version_info[:2]
    from py_ci_shared import _ci_markers

    listed = {name for table in (_ci_markers._SINCE, _ci_markers._UNTIL) for group in table.values() for name in group}
    assert {name for name in listed if in_stdlib(name, here, None) is not False} <= names
    assert not {name for name in listed if in_stdlib(name, here, None) is False} & names
    assert _ci_markers._POSIX_ONLY | _ci_markers._WINDOWS_ONLY <= names | listed


def test_a_package_from_outside_is_never_part_of_the_standard_library() -> None:
    assert not any(is_stdlib(name) or ever_stdlib(name) for name in ("numpy", "pytest", "yaml", "tomli", "never_there"))
