"""What a user can set in the table or start from the command line is named in a document that a user reads.

The variables have a gate for this, ``readme_env_var_parity`` (its table is in ``pyproject.toml``).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from py_ci_shared._core.config import PLUGIN_KEYS, RESERVED_KEYS, TABLE_KEYS
from py_ci_shared._core.shared_helpers import is_main_guard

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src" / "py_ci_shared"
DOCUMENTS = {name: (ROOT / name).read_text(encoding="utf-8") for name in ("README.md", "CLAUDE.md", "WRITING_TESTS.md")}
#: Command lines that no user starts by this name, and who does.
INTERNAL = {
    "_consumers": "the scheduled jobs of this repository",
    "_core.open_audit": "whoever measures what the gates read from the disk",
    "_mutation_worker": "mutation_teeth, as a child process",
    "code_audit.cli": "`python -m py_ci_shared.code_audit`",
}


def _named(word: str, text: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(word)}(?![\w-])", text) is not None


def _started_with_python_m() -> "list[str]":
    files = sorted(PACKAGE.rglob("*.py"))
    guarded = [p for p in files if any(map(is_main_guard, ast.parse(p.read_text(encoding="utf-8")).body))]
    names = [p.relative_to(PACKAGE).with_suffix("").as_posix().replace("/", ".") for p in guarded]
    return [name[: -len(".__main__")] if name.endswith(".__main__") else name for name in names]


@pytest.mark.parametrize("key", [*TABLE_KEYS, *sorted(RESERVED_KEYS)])
def test_the_readme_section_about_the_table_names_every_key(key: str):
    section = re.search(r"^## Configuring gates.*?(?=^## )", DOCUMENTS["README.md"], re.MULTILINE | re.DOTALL)
    assert section is not None
    assert _named(key, section[0]), f"`{key}` is accepted in [tool.py_ci_shared]; say in the README section `Configuring gates` what it does"


@pytest.mark.parametrize("key", PLUGIN_KEYS)
def test_the_readme_names_every_plugin_switch(key: str):
    assert _named(key, DOCUMENTS["README.md"])


def test_every_command_line_is_named_in_a_document():
    modules = _started_with_python_m()
    assert len(modules) > 30, "the search for command lines lost its subject"
    unnamed = [m for m in modules if m not in INTERNAL and not any(_named(m, text) for text in DOCUMENTS.values())]
    assert unnamed == [], f"`python -m py_ci_shared.<module>` works for these, and none of {', '.join(DOCUMENTS)} says so"
    assert sorted(set(INTERNAL) - set(modules)) == [], "no command line of its own any more: remove it from INTERNAL"
